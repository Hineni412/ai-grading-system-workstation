// Executed in the offline browser. Only return counters, never question text or identities.
module.exports = async function checkPages() {
    const bad=[]
    const raw=/\\(?:[dt]?frac|sqrt|begin\s*\{|times|left|right)/
    let states=0, formulas=0, representatives=0, standouts=0, windows=0
    const fail=reason=>bad.push([current().q?.id||index,current().kind,reason])
    function mathCheck(root,visible) {
        if (root.querySelector(".formula-text,.katex-error")) fail("formula fallback")
        if (raw.test(visible ? root.innerText : root.textContent)) fail("bare math")
    }
    // Include all expanded stems, step notes, folded rows, variants and popups.
    const fragments=new Set()
    function gather(value) {
        if (typeof value==="string" && (value.includes("data-latex")||raw.test(value))) fragments.add(value)
        else if (value && typeof value==="object") Object.values(value).forEach(gather)
    }
    gather(qs)
    for (const fragment of fragments) {
        const root=document.createElement("div")
        root.innerHTML=fragment
        root.querySelectorAll("img").forEach(img=>img.remove())
        hydrate(root)
        mathCheck(root,false)
        formulas+=root.querySelectorAll(".katex").length
    }
    async function inspect() {
        await Promise.all([...stage.querySelectorAll("img")].map(img=>img.decode()))
        await document.fonts.ready
        layout()
        states++
        mathCheck(stage,true)
        if(stage.querySelector(".expand") || el("names")) fail("retired control")
        const selectors="header,footer,#rail,.opening,.opening section,.star,.star>div,.reading,.reading>.rich,.metrics,.cue,.bottom,.step-card,.topics,.topics article,.chart,.bars,.chart-row,.option,.spotlight,.examples,.overlay"
        for (const n of [frame,stage,...document.querySelectorAll(selectors)]) {
            if (n.hidden || n.scrollHeight>n.clientHeight+1 || n.scrollWidth>n.clientWidth+1)
                fail([n.id||n.className||n.tagName,n.scrollWidth-n.clientWidth,n.scrollHeight-n.clientHeight])
        }
        for (const node of stage.querySelectorAll(".rich,.number,.cue,.metrics,.step-card,.band,.star,.reminder,h1,h2,.katex,.examples,.spotlight,.option"))
            if(parseFloat(getComputedStyle(node).fontSize)<27.98) fail("small type")
        for (const sheet of stage.querySelectorAll(".sheet")) {
            const sample=current().q[sheet.dataset.source]
            if (!canZoom(sample)) continue
            windows++
            const [x,y,w,h]=sample.workBox
            if (w<.44 || h<.36 || x<0 || y<0 || x+w>1.000001 || y+h>1.000001) fail("bounds")
            const area=sheet.parentElement.getBoundingClientRect(), rect=sheet.getBoundingClientRect()
            if (!state.whole && !state.focus && (Math.abs(rect.x+(x+w/2)*rect.width-area.x-area.width/2)>3 ||
                Math.abs(rect.y+(y+h/2)*rect.height-area.y-area.height/2)>3 || !sheet.style.transform))
                fail("centering")
        }
    }
    go(0)
    await inspect()
    go(1)
    await inspect()
    if (lesson.private && topicList.length) {
        stage.querySelector(".number[data-act=people]").click()
        if (!directory.rows.length || !directory.rows.every(r=>r.loss)) fail("topic membership")
        modal.close()
    }
    showAll=true
    for (const q of qs) {
        choose(q.id)
        const tabs=pages.filter(p=>p.q===q)
        if(tabs.length>3 || (q.objective && tabs.length>2) || tabs[0].kind!=="diagnosis") fail("tabs")
        if (q.objective) {
            const sum=q.answers.reduce((n,x)=>n+groupSize(x.group),0)
            if(sum!==groupSize(q.lost) || groupSize(q.correct)+sum!==groupSize(q.group)) fail("distribution totals")
            if((q.bars.length || q.other!=null) && tabs[1]?.kind!=="chart") fail("chart missing")
            if(tabs.some(p=>p.kind==="paper")) fail("letter scan")
        }
        if (lesson.private) {
            const blank=q.causes.find(x=>x.label==="空白")
            if(blank) {
                openDirectory({dataset:{id:blank.group,label:"空白",scope:q.id}})
                if(directory.mode!=="all" || modal.querySelectorAll(".person").length!==groupSize(blank.group)
                    || !modal.querySelector(".filter-bar p")) fail("empty fallback")
                modal.close()
            }
            if(q.standouts!=null) {
                const audience=lesson.audience
                const winners=lesson.groups[q.standouts].people
                const rates=audience.standoutRates[q.id]
                let last=Infinity
                for(const i of winners) {
                    const total=audience.profiles[i].rate, gain=rates[i]-total
                    if (total>=85 || rates[i]<(q.objective?100:80) || gain<18-1e-8 || gain>last+1e-8 ||
                        rates[i]<=q.rate+9.949 || q.rate>85) fail("standout eligibility")
                    last=gain
                }
                if(!stage.querySelector(".spotlight")?.innerText.includes(audience.roster[winners[0]].replace(" · ","·")))
                    fail("praise order")
                if (!standouts++) {
                    stage.querySelector(".spotlight button")?.click()
                    if (modal.querySelectorAll(".person").length!==winners.length ||
                        !modal.querySelector(".person small")) fail("praise detail")
                    modal.close()
                }
            }
        }
        for(const p of tabs) {
            go(pages.indexOf(p))
            await inspect()
            if(p.kind==="chart") {
                const rows=[...stage.querySelectorAll(".chart-row")]
                if(rows.length!==q.bars.length || (q.segment==="fill" && rows.length>5)) fail("bars")
                rows.forEach((r,i)=>{
                    const g=q.bars[i].group
                    const share=100*groupSize(g)/groupSize(q.lost)
                    if(Math.abs(parseFloat(r.querySelector(".track i").style.width)-share)>.001) fail("bar width")
                    if (!lesson.private) {
                        if (r.querySelector(".examples")) fail("names in share")
                        return
                    }
                    const names=window["classroom"].hopeful(g,q.id)
                    const visible=r.querySelector(".examples").innerText
                    if (names.length) representatives++
                    if (!names.slice(0,2).every(n=>visible.includes(n.replace(" · ","·")))) fail("representatives")
                })
                if(q.other!=null) {
                    action("other")
                    if(modal.querySelectorAll(".chip").length!==q.answers.filter(x=>x.folded).length) fail("folded")
                    mathCheck(el("contents"),true)
                    modal.close()
                }
            }
            if(["diagnosis","chart"].includes(p.kind) && q.answer) {
                action("answer")
                await inspect()
            }
            if (p.kind==="paper") {
                for (const mark of q.sample.marks) {
                    action("mark")
                    await inspect()
                    if (!mark.boxes.length) continue
                    action("focus")
                    await inspect()
                    const box=stage.querySelector(".box").getBoundingClientRect()
                    const rect=stage.querySelector(".sheet").getBoundingClientRect()
                    const [x,y,w,h]=mark.boxes[0]
                    if (Math.abs(box.x-rect.x-x*rect.width)>2 || Math.abs(box.y-rect.y-y*rect.height)>2 ||
                        Math.abs(box.width-w*rect.width)>2 || Math.abs(box.height-h*rect.height)>2)
                        fail("red box registration")
                    const focusButton=stage.querySelector('[data-act="focus"]').getBoundingClientRect()
                    if (focusButton.y<stage.getBoundingClientRect().y || focusButton.bottom>stage.getBoundingClientRect().bottom)
                        fail("focus button outside stage")
                }
            }
            if (p.kind==="paper" && q.contrast) {
                action("pair")
                await inspect()
            }
            if(p.kind==="steps") {
                while(state.step+1<q.steps.length) {action("step");await inspect()}
                action("board")
                await inspect()
            }
        }
    }
    if(!formulas || (lesson.private&&!standouts) || (!lesson.imported&&!windows)) fail("missing evidence")
    if (lesson.private && qs.some(q=>q.bars.length) && !representatives) fail("missing examples")
    return {states,formulas,representatives,standouts,windows,bad}
}
