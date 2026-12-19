const canvas = /** @type {HTMLCanvasElement} */ (el("ink"))
const context = canvas.getContext("2d")
let stroke = null, deadline = 0, remaining = 0, timer = 0

function updateClock() {
    const clock = el("clock")
    if (!clock) return
    if (deadline) remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000))
    clock.textContent = remaining ? `${fmt(Math.floor(remaining/60))}:${fmt(remaining%60)} ${deadline ? "暂停" : "继续"}`
        : deadline ? "时间到" : "00:00"
    if (!remaining) clearInterval(timer)
}

function resetClock() {
    clearInterval(timer)
    deadline = remaining = 0
}

function start(seconds) {
    resetClock()
    deadline = Date.now() + seconds * 1000
    timer = window.setInterval(updateClock, 200)
    updateClock()
}

function clearInk() {
    stroke = null
    context.clearRect(0, 0, canvas.width, canvas.height)
}

function setTool(name) {
    tool = name
    canvas.style.pointerEvents = tool ? "auto" : "none"
    document.querySelectorAll("[data-tool]").forEach(b =>
        b.setAttribute("aria-pressed", String(tool === b.getAttribute("data-tool"))))
}

function draw(event) {
    if (stroke !== event.pointerId) return
    context.lineTo(event.offsetX, event.offsetY)
    context.stroke()
    context.beginPath()
    context.moveTo(event.offsetX, event.offsetY)
}
canvas.onpointerdown = event => {
    if (!tool) return
    canvas.setPointerCapture(event.pointerId)
    stroke = event.pointerId
    context.globalCompositeOperation = tool === "eraser" ? "destination-out" : "source-over"
    context.strokeStyle = tool === "marker" ? "rgba(255,202,12,.36)" : "#dc3826"
    context.lineWidth = tool === "eraser" ? 44 : tool === "marker" ? 25 : 4
    context.lineCap = "round"
    context.beginPath()
    context.moveTo(event.offsetX + .01, event.offsetY)
    context.moveTo(event.offsetX, event.offsetY)
    draw(event)
}
canvas.onpointermove = draw
canvas.onlostpointercapture = () => { stroke = null }

function resize() {
    canvas.width = canvas.clientWidth * devicePixelRatio
    canvas.height = canvas.clientHeight * devicePixelRatio
    context.scale(devicePixelRatio, devicePixelRatio)
    layout()
}

function pens(open) {
    el("pens").hidden=!open
    el("penButton").setAttribute("aria-expanded",String(open))
    if (!open) setTool("")
}

function showVariant(q) {
    popup("当堂变式 · "+q.variants[state.variant].match,exercise(q,state.variantAnswer))
    updateClock()
}

function action(key,node=null) {
    const page=current(), q=page.q
    switch (key) {
        case "prev": return turn(-1)
        case "next": return turn(1)
        case "jump": return go(Number(node.dataset.id))
        case "pick": return choose(node.dataset.id)
        case "all": case "easy": case "order":
            if (key==="order") byPaper=!byPaper
            else showAll=key==="all"
            return rebuild(q,page.kind)
        case "menu": return popup("课堂目录",`<div class="menu">${pages.map((p,i)=>
            `<button data-act="jump" data-id="${i}" aria-current="${i===index}">${fmt(i+1)}　${esc(label(p))}</button>`).join("")}
            ${button("end","本课避坑清单")}</div>`)
        case "end": {
            const tips=[...new Set([...focusSet].sort((a,b)=>a.rate-b.rate).map(x=>x.tip))].slice(0,3)
            return popup("本课避坑清单",tips.map(t=>`<p>✓　${esc(t)}</p>`).join(""))
        }
        case "board":
            state.board=!state.board
            pens(state.board)
            if (state.board) setTool("pen")
            break
        case "pens": return pens(el("pens").hidden)
        case "question": return drawer(el("drawer").hidden)
        case "closeQ": return drawer(false)
        case "people": return window["classroom"].open(node)
        case "other": return popup("其他错答明细",`<div class="metrics">${q.answers.filter(x=>x.folded)
            .map(x=>`<span class="chip">${x.text} ${tally(x.group,"此项错答",q.id)}</span>`).join("")}</div>`)
        case "filter": case "cls": return window["classroom"].select(key,node.dataset.id)
        case "answer": state.answer=!state.answer; break
        case "step": case "lastStep": state.step+=key==="step"?1:-1; break
        case "detail":
            return popup(q.label+" · 完整诊断",`<div class="metrics">${distribution(q,true)}</div>
                ${q.hint ? `<p>题库提示　${q.hint.text}　${q.hint.reason}</p>` : ""}
                <p>参与统计 ${tally(q.group,"参与统计")}　失分 ${tally(q.lost,"本题失分",q.id)}</p>`)
        case "clue":
            return popup("破题线索",
                (q.hidden?`<p>隐含条件与转化　${q.hidden}</p>`:"")+
                [["先备知识",q.prerequisite],["识别题型",q.model],["联想方法",q.method]]
                    .filter(x=>x[1]).map(x=>`<p><b>${x[0]}</b>　→　${esc(x[1])}</p>`).join(""))
        case "ref": return popup(`深圳中考同型 · ${q.reference.year || ""} 第 ${q.reference.number} 题`,
            `<p>${esc(q.reference.model)}</p>`+stem(q.reference)+(q.reference.answer?`<div class="rich">参考答案　${q.reference.answer}</div>`:""))
        case "cycle": case "variant":
            resetClock()
            state.variant=key==="cycle"?(state.variant+1)%q.variants.length:0
            state.variantAnswer=false
            return showVariant(q)
        case "solution":
            if (!modal.open) return popup("参考答案",`<div class="rich">${q.answer}</div>`)
            state.variantAnswer=!state.variantAnswer
            resetClock()
            return showVariant(q)
        case "whole": state.whole=state.focus || !state.whole; state.focus=false; break
        case "pair": state.pair=!state.pair; state.whole=state.focus=false; break
        case "alternative": return popup("同学另解",q.contrast.alternative)
        case "focus": state.focus=!state.focus; state.whole=false; break
        case "mark":
            state.mark=state.mark+1>=q.sample.marks.length?-1:state.mark+1
            state.focus=false
            break
        case "start": return start(q.countdown)
        case "pause":
            if (deadline) {
                clearInterval(timer)
                deadline=0
                updateClock()
            } else if (remaining) start(remaining)
            return
        case "close": return modal.close()
        case "tool": return setTool(tool===node.dataset.tool?"":node.dataset.tool)
        case "clear": return clearInk()
        case "full":
            if (window.parent !== window) return window.parent.postMessage("lesson-fullscreen","*")
            if (document.fullscreenElement) document.exitFullscreen()
            else document.documentElement.requestFullscreen().catch(()=>popup("全屏","请按 F11 进入浏览器全屏。"))
            return
        default: return
    }
    if (!["focus","mark"].includes(key)) clearInk()
    render()
}

document.addEventListener("click", event => {
    const target = /** @type {HTMLElement} */ (event.target)
    const node = /** @type {HTMLElement} */ (target.closest("[data-act]"))
    if (target===el("drawer")) return drawer(false)
    if (target.closest("#track")) {
        const rect=el("track").getBoundingClientRect()
        go(Math.min(pages.length-1,Math.floor(pages.length*(event.clientX-rect.left)/rect.width)))
    } else if (node) action(node.dataset.act, node)
    else if (target === modal) modal.close()
})
document.addEventListener("keydown", e => {
    if (e.ctrlKey || e.metaKey || e.altKey) return
    const key = e.key.toLowerCase()
    if (modal.open) return
    if (key === "q" && !e.repeat) return action("question")
    if (key === "escape") {
        if (window.parent !== window && el("drawer").hidden) window.parent.postMessage("lesson-escape","*")
        drawer(false)
        pens(false)
        return
    }
    if (["arrowright","arrowdown","pagedown"," ","arrowleft","arrowup","pageup"].includes(key)) {
        e.preventDefault()
        turn(["arrowleft","arrowup","pageup"].includes(key) ? -1 : 1)
    }
})
modal.addEventListener("close", () => { if (!modal.open) { resetClock(); el("contents").replaceChildren() } })
document.onfullscreenchange = () => { el("full").textContent = document.fullscreenElement ? "退出全屏" : "全屏" }
new ResizeObserver(resize).observe(canvas)
function presentQuestion(id, kind) {
    if (id && !showAll && !pages.some(p=>p.q?.id===id)) {
        showAll=true
        pages=itinerary(true,byPaper)
    }
    const target = pages.findIndex(p=>p.q?.id===id && p.kind===kind)
    const next = target<0 ? Math.max(0,pages.findIndex(p=>p.q?.id===id)) : target
    if (next!==index || !frame.dataset.kind) go(next)
}
if (window.parent!==window) {
    window.addEventListener("message", event=>{
        const data=event.data
        if(event.source===window.parent && data?.type==="lesson-select") presentQuestion(data.id,data.kind)
    })
}
presentQuestion(lesson.start,lesson.page)
resize()
