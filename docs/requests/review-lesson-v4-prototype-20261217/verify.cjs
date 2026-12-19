const path = require("node:path")
const fs = require("node:fs")
const { pathToFileURL } = require("node:url")
const assert = require("node:assert/strict")
const { chromium } = require("../../../frontend/node_modules/playwright")
const dir = path.resolve(__dirname, "../../../.audit/TEST-review-lesson-v4-20261217")
const shots = path.join(dir, "shots")
const ids = process.argv.slice(2)
fs.mkdirSync(shots, { recursive:true })

async function exercise(browser, source, width) {
    const page = await browser.newPage({viewport:{width,height:width*9/16},offline:true,reducedMotion:"reduce"})
    page.setDefaultTimeout(3500)
    const issues = [], stat = {slides:0, states:0}
    const file = source.replace(".html","")
    page.on("pageerror", e => issues.push(["script",e.name,e.stack?.match(/html:(\d+):(\d+)/)?.[1]]))
    page.on("console", m => { if (m.type() === "error") issues.push(["console",m.location().lineNumber]) })
    page.on("request", r => { if (/^https?:/.test(r.url())) issues.push(["network"]) })
    await page.goto(pathToFileURL(path.join(dir,source)).href)
    await page.evaluate(() => document.fonts.ready)
    const photo = name => page.screenshot({path:path.join(shots,`${file}-${width}-${name}.png`)})
    const act = name => page.locator(`[data-act="${name}"]`).first().click()
    const key = k => page.keyboard.press(k)
    const check = async (fn,name)=>assert.ok(await page.evaluate(fn),name)
    const close = ()=>act("close")
    const pick = id=>page.locator(`#rail [data-id="${id}"]`).click()
    const tab = label=>page.locator("#tabs button",{hasText:label}).click()
    const open = async name=>{
        await act(name)
        await check(()=>modal.open && !!el("contents").textContent.trim(),"dialog "+name)
    }
    const info=await page.evaluate(()=>({
        sid:lesson.sid,private:lesson.private,imported:lesson.imported,total:pages.length,
        high:qs.find(q=>!focusSet.has(q))?.id,
        worst:[...focusSet].sort((a,b)=>groupSize(b.lost)-groupSize(a.lost))[0].id,
        scan:qs.find(q=>q.contrast && q.sample?.marks[0]?.boxes.length)?.id,
        ref:qs.find(q=>q.reference && !q.objective && q.steps.length)?.id,
        fill:qs.find(q=>q.segment==="fill" && q.other!=null)?.id,
        variant:qs.find(q=>q.variant && !q.objective && q.steps.length)?.id
    }))
    stat.slides=info.total
    assert.ok(info.total<=({7:15,14:26,15:20}[info.sid]||Infinity),"slide cap")
    await check(()=>current().kind==="overview" && pages[1].kind==="route" &&
        qs.every(q=>focusSet.has(q)===(q.rate<75||q.topic!=null)) &&
        el("rail").children.length===focusSet.size,"default focus")
    await check(()=>lesson.groups.every(g=>lesson.private ?
        g.people.length===g.count && new Set(g.people).size===g.count &&
            g.people.every(i=>lesson.audience.roster[i]) : Object.keys(g).join()==="count"),"group membership")
    if (info.private) {
        await check(()=>lesson.audience.profiles.every(p=>
            p.topHalf===(p.total>=lesson.overview.median || p.rate>=60)),"profile")
        await page.locator(".star .number").first().click()
        await check(()=>modal.open && !modal.querySelector('[data-act="filter"]') &&
            modal.querySelectorAll(".person").length===groupSize(lesson.praise[0].group),"praise")
        await close()
        await key("n")
        await check(()=>!el("names") && !!stage.querySelector(".star span"),"always visible highlights")
        await photo("overview")
    } else {
        await check(()=>!lesson.audience && !window["classroom"] && !stage.querySelector("[data-act=people]") &&
            !/"(score|profiles|total|people|topHalf|cls|partial|losses|topicCases|roster)":/.test(el("lesson").textContent),"public projection")
    }
    await key("Space")
    await check(()=>index===1,"space")
    await page.locator(".topics .pick").first().click()
    await check(()=>current().kind==="diagnosis","route")
    await act("all")
    await check(()=>showAll && el("rail").children.length===qs.length,"all")
    await pick(info.high)
    await check(()=>current().kind==="diagnosis" && current().q.rate>=75 &&
        el("rail").querySelector(".active").dataset.id===current().q.id,"high-score jump")
    await act("easy")
    await check(()=>!showAll && focusSet.has(current().q),"restore focus")
    await pick(info.worst)
    await key("q")
    await check(()=>!el("drawer").hidden && !!el("original").innerHTML,"Q click toggle")
    if (info.private && !info.imported) await photo("drawer")
    await key("q")
    await check(()=>el("drawer").hidden,"Q off")
    await act("question")
    await check(()=>!el("drawer").hidden,"button open")
    await act("question")
    await check(()=>el("drawer").hidden,"button close")
    await act("question")
    await key("Escape")
    await check(()=>el("drawer").hidden,"escape")
    await key("q")
    await act("closeQ")
    await key("q")
    await page.locator("#drawer").click({position:{x:3,y:3}})
    await check(()=>el("drawer").hidden && !stage.querySelector(".expand"),"mask close")
    if(info.private) {
        await page.locator(".metrics button.number").first().click()
        await check(()=>{
            const rows=directory.rows, hopes=rows.filter(r=>r.hopeful)
            return rows.length===groupSize(current().q.lost) && directory.mode===(hopes.length?"hope":"all") &&
                modal.querySelectorAll(".person").length===(hopes.length||rows.length) &&
                rows.every(r=>r.hopeful===(!r.loss.blank && (r.loss.partial ||
                    ["局部失误","规范扣分"].includes(r.loss.tag) || r.profile.topHalf))) &&
                rows.every((r,i)=>!i||compareCases(rows[i-1],r)<=0)
        },"default list and ranking")
        const all=page.locator('[data-act="filter"][data-id="all"]')
        await all.click()
        await check(()=>modal.querySelectorAll(".person").length===groupSize(current().q.lost),"full group")
        if (await page.locator('[data-act="filter"][data-id="near"]').count()) {
            await page.locator('[data-act="filter"][data-id="near"]').click()
            await check(()=>directory.rows.filter(r=>r.near).length===modal.querySelectorAll(".person").length,"near")
        }
        if(file.includes("-all-")) {
            await page.locator('[data-act="cls"]').nth(1).click()
            await all.click()
            await check(()=>directory.cls && directory.rows.filter(r=>r.profile.cls===directory.cls).length===
                modal.querySelectorAll(".person").length,"class")
        }
        await close()
        if (!info.imported) await photo("diagnosis")
    }
    if(info.fill) {
        await act("all")
        await pick(info.fill)
        await tab("错解分布图")
        await check(()=>!!stage.querySelector(".track i"),"bars")
        await photo("chart")
        await act("other")
        await check(()=>modal.open && modal.querySelectorAll(".chip").length>0,"details")
        await close()
        if(info.private) {
            await page.locator(".chart-row button.number").first().click()
            await check(()=>modal.open && !!modal.querySelector(".person"),"bar filter")
            await close()
        }
    }
    if(info.scan && info.private) {
        await act("all")
        await pick(info.scan)
        await tab("高清真卷")
        await page.waitForFunction(()=>stage.querySelector(".sheet img")?.naturalWidth)
        await check(()=>!state.whole && !!stage.querySelector(".sheet").style.transform,"work box")
        await act("whole")
        await check(()=>state.whole && !stage.querySelector(".sheet").style.transform,"whole")
        await act("whole")
        await check(()=>stage.clientHeight>=frame.clientHeight*.85 && !stage.querySelector(".box"),"paper")
        await photo("scan")
        await page.locator(".paper").click()
        await act("focus")
        await check(()=>stage.querySelector(".box") && stage.querySelector(".sheet").style.transform.includes("scale"),"focus")
        await photo("focus")
        const before=await page.evaluate(()=>index)
        await act("pair")
        await check(()=>stage.querySelectorAll(".pair img").length===2 &&
            current().q.sample.image!==current().q.contrast.image,"comparison")
        await photo("pair")
        if (await page.locator('[data-act=alternative]').count()) {await open("alternative");await close()}
        await act("pair")
        assert.equal(await page.evaluate(()=>index),before)
        await tab("规范解答")
        await open("clue")
        await close()
        await act("board")
        await check(()=>!el("pens").hidden && tool==="pen" && stage.clientWidth===frame.clientWidth/2,"board")
        await page.mouse.move(width*.61,280)
        await page.mouse.down()
        await page.mouse.move(width*.85,340,{steps:6})
        await page.mouse.up()
        await check(()=>context.getImageData(0,0,canvas.width,canvas.height).data.some(x=>x),"ink")
        await act("clear")
        await act("board")
        if (info.ref) {
            await pick(info.ref)
            await tab("规范解答")
            await open("ref")
            await close()
        }
        await pick(info.variant)
        await tab("规范解答")
        await open("variant")
        for(const n of [2,3,1]) {
            await act("time"+n)
            assert.equal(await page.evaluate(()=>remaining),n*60)
        }
        await page.waitForFunction(()=>remaining===59)
        await act("pause")
        await photo("timer")
        await page.locator('#modal [data-act="solution"]').click()
        await check(()=>state.variantAnswer && remaining===0,"exercise answer")
        await close()
        await tab("题面诊断")
        await check(()=>!state.answer,"no spoiler")
        await act("answer")
        await check(()=>state.answer && stage.querySelector(".cue"),"answer and tip")
        await act("easy")
    } else if(!info.imported) assert.ok(info.scan,"scan availability")
    const result=await page.evaluate(require("./checks.cjs"))
    await check(()=>!document.querySelector(".formula-text,.katex-error") &&
        !/\\(?:[dt]?frac|sqrt|begin\{|times|left|right)/.test(stage.innerText),"formula integrity")
    stat.formulas=result.formulas
    stat.windows=result.windows
    issues.push(...result.bad)
    stat.states=result.states
    console.log(file,width,JSON.stringify(stat),"issues",issues.length,JSON.stringify(issues.slice(0,6)))
    await page.close()
    return issues.length
}

async function run() {
    const browser = await chromium.launch({headless:true, args:["--disable-background-networking"]})
    let failures=0
    try {
        const files = fs.readdirSync(dir).filter(f=>/^S\d+-(all|c\d+)-(share|classroom)\.html$/.test(f) &&
            (!ids.length || ids.includes(f.split("-").slice(0,2).join("-"))))
        assert.ok(files.length && (!ids.length || files.length === ids.length*2))
        for(const file of files) {
            for(const width of [1280,1920]) {
                try { failures+=await exercise(browser,file,width) }
                catch(e) {
                    failures++
                    console.log(file,width,e.name, e.name==="AssertionError" ? e.message.split("\n")[0] : "",
                        e.stack?.match(/verify\.cjs:(\d+):\d+/)?.[1])
                }
            }
        }
    } finally {
        await browser.close()
    }
    if(failures) process.exitCode=1
}
run().catch(e=>{console.error(e.name);process.exitCode=1})
