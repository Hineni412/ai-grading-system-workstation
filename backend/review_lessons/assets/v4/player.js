const el = id => document.getElementById(id)
const stage = el("stage"), frame = el("frame")
const modal = /** @type {HTMLDialogElement} */ (el("modal"))

let byPaper = false, showAll = true, pages = itinerary(true,false), index = 0, tool = ""
const state = {whole:false, answer:false, step:0, board:false,
    mark:-1, focus:false, pair:false, variant:0, variantAnswer:false}
const current = () => pages[index]
const label = p => p.q ? p.q.label + " · " + p.label : p.label

const symbols = {
    "∠":"\\angle ", "△":"\\triangle ", "⊥":"\\perp ", "∥":"\\parallel ", "°":"^{\\circ}",
    "±":"\\pm ", "×":"\\times ", "÷":"\\div ", "≤":"\\le ", "≥":"\\ge ", "≠":"\\ne ",
    "≈":"\\approx ", "∵":"\\because ", "∴":"\\therefore ", "·":"\\cdot ", "⋅":"\\cdot ",
    "²":"^{2}", "³":"^{3}"
}
function cleanLatex(source) {
    return source.replace(/[！-～]/g, s=>String.fromCharCode(s.charCodeAt(0)-0xfee0))
        .replace(/　/g," ").replace(/[−﹣]/g,"-").replace(/[。、]/g,c=>c==="。" ? "." : ",")
        .replace(/(?<!\\)%/g,"\\%")
        .replace(/_{2,}/g,s=>"\\underline{\\hspace{"+Math.min(6,s.length*.6).toFixed(1)+"em}}")
        .replace(/[∠△⊥∥°±×÷≤≥≠≈∵∴·⋅²³]/g,c=>symbols[c])
        .replace(/\\(?:text|operatorname)\{[^{}]*\}|[\p{Script=Han}]+/gu,
            s=>s.startsWith("\\")?s:"\\text{"+s+"}")
}

function hydrate(root) {
    root.querySelectorAll("img[data-lesson-asset]").forEach(img => {
        img.src = lesson.images[img.dataset.lessonAsset]
        img.onload = layout
    })
    root.querySelectorAll("[data-latex]").forEach(node => {
        const source = cleanLatex(node.dataset.latex)
        try {
            window["katex"].render(source, node, {throwOnError:true, strict:"ignore", trust:false,
                maxExpand:500, output:"html", displayMode:node.dataset.display === "true"})
        } catch {
            node.classList.add("formula-text")
            node.textContent="（公式格式异常）"
        }
    })
}

function positionSheets() {
    const q=current().q
    stage.querySelectorAll(".sheet").forEach(node=>{
        const sheet=/** @type {HTMLElement} */ (node)
        const image=sheet.querySelector("img"), area=sheet.parentElement
        if(!image.naturalWidth) return
        const ratio=Math.min(area.clientWidth/image.naturalWidth,area.clientHeight/image.naturalHeight)
        const w=image.naturalWidth*ratio,h=image.naturalHeight*ratio
        sheet.style.width=w+"px"
        sheet.style.height=h+"px"
        const sample=q[sheet.dataset.source]
        const mark=!state.pair && state.focus && sample.marks[state.mark]?.boxes[0]
        const target=mark || (!state.whole && canZoom(sample) && sample.workBox)
        sheet.style.transform=""
        if (!target) return
        const [x,y,a,b]=target
        const scale=Math.max(1,Math.min(mark?7:4, (mark ? .78 : 1)*Math.min(area.clientWidth/(w*a),area.clientHeight/(h*b))))
        sheet.style.transform=`translate(${(.5-x-a/2)*w*scale}px,${(.5-y-b/2)*h*scale}px) scale(${scale})`
    })
}

function canZoom(sample) {
    const box=sample?.workBox
    return box && (box[2]<.85 || box[3]<.85)
}

function papers(q, single) {
    const mark = q.sample.marks[state.mark]
    const boxes = (mark?.boxes || []).map(([x,y,w,h]) => `<i class="box"
        style="left:${100*x}%;top:${100*y}%;width:${100*w}%;height:${100*h}%"></i>`).join("")
    const sheet = source=>`<div class="sheet" data-source="${source}">
        <img src="${lesson.images[q[source].image]}" alt="已遮挡身份区域的作答">
        ${single?boxes:""}</div>`
    const view = canZoom(q.sample)||(!single && canZoom(q.contrast)) ?
        button("whole",state.whole && !state.focus?"聚焦作答区":"看整框原卷") : ""
    if(!single) return `<section class="pair"><div>${sheet("sample")}<b>${esc(q.sample.label)}</b></div>
        <div>${sheet("contrast")}<b>${esc(q.contrast.label)}</b></div></section>
        <div class="overlay">${view}${q.contrast.alternative?button("alternative","另解摘要"):""}
        ${button("pair","单卷找茬","action")}</div>`
    const reveal=q.sample.marks.length ? button("mark",!mark?"显示批注":
        state.mark+1===q.sample.marks.length?"收起批注":"下一处","action"):""
    return `<div class="paper" data-act="mark">${sheet("sample")}</div>
        <div class="overlay">${mark?`<span>第 ${mark.step} 步　${mark.brief}</span>`:""}
        ${view}${mark?.boxes.length?button("focus",state.focus?"返回作答区":"聚焦该处"):""}
        ${reveal}${q.contrast?button("pair","双栏对比"):""}</div>`
}

function layout() {
    if (current().kind==="paper") positionSheets()
    const box = stage.querySelector(".reading")
    if (!box) return
    const content = box.firstElementChild
    content.removeAttribute("hidden")
    const blocks = Array.from(content.children)
    for (const block of blocks) block.removeAttribute("hidden")
    box.classList.remove("shortened","compact")
    const fits = () => content.scrollHeight<=box.clientHeight && content.scrollWidth<=box.clientWidth+1
    if (fits()) return
    box.classList.add("compact")
    const figures = blocks.filter(b=>b.querySelector("img"))
    if (figures.length===2 && figures.every(b=>b.querySelectorAll("img").length===2))
        figures.forEach(b=>b.classList.add("options"))
    if (figures.length===1 && !figures[0].textContent.trim()) figures[0].classList.add("figure")
    if (fits()) return

    // Keep whole paragraphs, especially the selected sub-question and its figure.
    // The full, unabridged statement stays available in the reader and Q drawer.
    box.classList.add("shortened")
    const q = current().q
    const part = Number(q.id.match(/\(P(\d+)\)/)?.[1])
    const focus = blocks.findIndex(b=>part && new RegExp(`^\\s*[（(]${part}[）)]`).test(b.textContent))
    const paired = figures.length>1 && blocks.length===figures.length*2 && part<=figures.length
    const priority = blocks.map((block,i)=>{
        if (paired) return Math.floor(i/2)===part-1 ? 5 : 0
        if (i===focus) return 5
        if (!i) return 4
        if (figures.includes(block)) return 3
        return i<focus ? 1 : 2
    })
    const ordered=blocks.map((_,i)=>i).sort((a,b)=>priority[a]-priority[b] || b-a)
    for(const i of ordered) {
        if (priority[i]>0 && fits()) break
        blocks[i].setAttribute("hidden","")
    }
    if (!fits() || !content.getBoundingClientRect().height) {
        content.setAttribute("hidden","")
    }
}

function renderNavigation() {
    const page=current(), q=page.q
    el("order").textContent = byPaper ? "卷面顺序 ⇄" : lesson.view==="themes" ? "通病专题 ⇄" : "按章归类 ⇄"
    el("order").hidden = lesson.view==="paper"
    el("course").textContent = `S${lesson.sid} · ${lesson.scope}`
    el("chapter").textContent = q?.label || page.label
    el("board").hidden = page.kind !== "steps"
    el("board").textContent = state.board ? "收起白板" : "半屏白板"
    el("question").hidden = !q?.stem
    el("page").textContent = `${index+1}/${pages.length}`
    el("progress").style.width = (index+1)*100/pages.length+"%"
    el("tabs").innerHTML = q ? pages.map((p,i)=>p.q===q ?
        `<button data-act="jump" data-id="${i}" aria-current="${i===index}"><i class="dot"></i>${p.label}</button>`:"").join("") : ""
    document.querySelectorAll("#filters button").forEach(b=>
        b.setAttribute("aria-pressed",String((b.getAttribute("data-act")==="all")===showAll)))
    const list = qs.filter(x=>showAll || focusSet.has(x))
    el("rail").innerHTML = list.map(x=>pick(x,x===q?"active":x.parent===q?.parent?"related":"")).join("")
    el("rail").classList.toggle("dense",list.length>14)
    el("rail").classList.toggle("long",list.length>20)
    el("rail").querySelector(".active")?.scrollIntoView({block:"nearest",inline:"nearest"})
    el("rail").querySelector(".active")?.setAttribute("aria-current","true")
    document.querySelectorAll("footer>[data-act=jump]").forEach(b=>b.toggleAttribute("hidden",!lesson.opening))
    document.querySelectorAll("footer>[data-act=jump]").forEach(b=>
        b.setAttribute("aria-current",String(Number(b.getAttribute("data-id"))===index)))
}

function render() {
    const {kind,q} = current()
    frame.dataset.kind=kind
    frame.classList.toggle("scan",kind==="paper")
    frame.classList.toggle("split",state.board)
    renderNavigation()
    switch (kind) {
        case "overview": stage.innerHTML=overview(); break
        case "route": stage.innerHTML=route(); break
        case "diagnosis": stage.innerHTML=diagnosis(q,state.answer); break
        case "chart": stage.innerHTML=chart(q,state.answer); break
        case "paper": stage.innerHTML=papers(q,!state.pair); break
        case "steps": stage.innerHTML=stepCard(q,state.step); break
    }
    hydrate(stage)
    stage.querySelectorAll(".sheet img").forEach(img=>img.addEventListener("load",()=>{if(img.isConnected) positionSheets()}))
    layout()
    document.fonts.ready.then(layout)
}

function go(target) {
    if (target<0 || target>=pages.length) return
    if (modal.open) modal.close()
    drawer(false)
    index=target
    Object.assign(state,{whole:false,answer:false,step:0,mark:-1,focus:false,board:false,pair:!!current().q?.compare,variantAnswer:false})
    resetClock()
    pens(false)
    clearInk()
    render()
    if (window.parent!==window && current().q) {
        window.parent.postMessage({type:"lesson-page", id:current().q.id, kind:current().kind}, "*")
    }
}

function rebuild(q, kind) {
    pages=itinerary(showAll,byPaper)
    const target = pages.findIndex(p=>p.kind===kind && p.q===q)
    go(target<0 ? (q && lesson.opening ? 2 : 0) : target)
}

function choose(id) {
    const q=qs.find(item=>item.id===id)
    if (!q) return
    if (!focusSet.has(q)) showAll=true
    rebuild(q,"diagnosis")
}

function turn(delta) {
    if (!el("drawer").hidden) {
        el("original").scrollBy(0,delta*el("drawer").clientHeight*.82)
    } else go(index+delta)
}

function drawer(show) {
    const panel=el("drawer")
    if (panel.hidden===!show || modal.open) return
    if (show) {
        if (el("question").hidden) return
        panel.innerHTML=`<div id="original"><button class="close" data-act="closeQ" aria-label="关闭原题">×</button>${stem(current().q)}</div>`
        hydrate(panel)
        panel.scrollTop=0
    } else panel.replaceChildren()
    panel.hidden=!show
    el("question").setAttribute("aria-expanded",String(show))
}

function popup(title, markup) {
    drawer(false)
    el("title").textContent=title
    el("contents").innerHTML=markup
    hydrate(el("contents"))
    if (!modal.open) modal.showModal()
    el("contents").scrollTop=0
}
