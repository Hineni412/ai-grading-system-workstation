const lesson = JSON.parse(document.getElementById("lesson").textContent)
const qs = lesson.questions
const topicList = lesson.topics
const fmt = n => String(n).padStart(2, "0")
const esc = text => String(text ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;")
const button = (action, text, cls = "") => `<button class="${cls}" data-act="${action}">${text}</button>`
const groupSize = id => lesson.groups[id].count
const qNumber = id => id.replace(/^Q/,"").replace(/\(P(\d+)\)/,"($1)")
const tally = (id, title, scope = "") => {
    const count = groupSize(id)
    if (!lesson.private || !count) return `<b class="number">${count}人</b>`
    return `<button class="number" data-act="people" data-id="${id}" data-label="${esc(title)}"
        data-scope="${esc(scope)}">${count}人</button>`
}
const stem = q => `<div class="rich">${q.stem || "本题仅有成绩记录，请对照试卷。"}</div>`
const pick = (q, cls="") => `<button data-act="pick" data-id="${esc(q.id)}"
    class="pick ${q.heat} ${cls}" aria-label="${esc(q.label)}">${esc(qNumber(q.id))}</button>`
const ranked = [...qs].sort((a,b)=>a.rate-b.rate)
const focusSet = new Set(qs.some(q=>q.heat !== "cool") ?
    qs.filter(q=>q.heat !== "cool" || q.topic != null) : ranked.slice(0,3))

// Each parent uses a shared set of tabs. Changing the active part changes all evidence.
const selected = new Map()
function itinerary(all, byPaper) {
    const groups = new Map()
    for (const q of qs) {
        if (!all && !focusSet.has(q)) continue
        const key = lesson.imported ? q.id : q.parent
        if (!groups.has(key)) groups.set(key, [])
        groups.get(key).push(q)
    }
    const result = [{kind:"overview",label:"考情与高光"}, {kind:"route",label:"专题与选题"}]
    const blocks = Array.from(groups, ([key, members]) => {
        const best = [...members].sort((a,b) => Number(focusSet.has(b))-Number(focusSet.has(a)) ||
            Number(!!b.sample)-Number(!!a.sample) || a.rate-b.rate)[0]
        const q = members.includes(selected.get(key)) ? selected.get(key) : best
        return {q, members, priority:Math.min(...members.map(m=>m.topic ?? 99))}
    })
    if (!byPaper) blocks.sort((a,b)=>a.priority-b.priority)
    for (const block of blocks) {
        const q=block.q
        const add = (kind,label) => result.push({kind,label,...block})
        add("diagnosis",q.objective?"题面":"题面诊断")
        if (q.objective && (q.bars.length || q.other!=null)) add("chart","错解分布图")
        if (q.sample) add("paper","高清真卷")
        if (!q.objective && q.steps.length) add("steps","规范解答")
    }
    return result
}

function overview() {
    const s=lesson.overview, p=s.prior
    const bars = s.bands.map((b,i)=>`<div class="band">
        <span>${b.low}–${i ? s.bands[i-1].low : 100}%</span>
        <i><em style="width:${groupSize(b.group)*100/groupSize(s.group)}%"></em></i>
        ${tally(b.group,`${b.low}% 起分段`)}</div>`).join("")
    const praise = lesson.praise.map((item,i)=>{
        const names = lesson.private ? window["classroom"].names(item.group) : []
        const award=item.label.replace(/ · 第 (.+) 题$/, " $1").replaceAll("（","(").replaceAll("）",")")
        const representative = names.length ? esc(names[0].replace(" · ","·"))+(names.length>1?" 等":"") : ""
        return `<div class="star"><div><i>${fmt(i+1)}</i><b>${esc(award)}</b>
            ${representative ? `<span>${representative}</span>` : ""}
            ${tally(item.group,item.label)}</div></div>`
    }).join("")
    return `<div class="opening">
        <section><h1>考情全景 <small>共 ${tally(s.group,"本场学生")}</small></h1>
        <div class="scoreline">均分 <strong>${s.avg}</strong> <span>中位数 <b>${s.median}</b></span></div>
        ${bars}
        ${p ? `<div class="prior">对比 S${p.sid} 同考 ${tally(p.group,"两场同考")}
            <b>${p.delta>0?"+":""}${p.delta} 个百分点</b></div>` : ""}
        <div class="tail">中档生 ${tally(s.middle,"中档生")}，卷尾连续空白达 15% ${tally(s.tail,"卷尾空白")}</div></section>
        <section><h1>高光时刻</h1>${praise}</section></div>`
}

function route() {
    if (!topicList.length) return `<h1>从这几道题开始</h1><div class="topics">
        ${ranked.slice(0,3).map(q=>`<article>${pick(q)}<h2>得分率 ${q.rate}%</h2>
        失分 ${tally(q.lost,q.label+"失分",q.id)}</article>`).join("")}</div>`
    return `<h1>哪些问题反复出现？</h1><div class="topics">${topicList.map((t,i)=>
        `<article><small>${fmt(i+1)}　${t.axis==="skill"?"关键步骤":"失误机制"}</small>
        <h2>${esc(t.title)}</h2>
        <div>本场失分 ${tally(t.lost,t.title,"@"+i)}</div>
        <div>跨题再错 ${tally(t.repeat,t.title+" · 跨题","@"+i)}</div>
        ${t.again==null?"":`<div>跨场再错 ${tally(t.again,t.title+" · 跨场","@"+i)}</div>`}
        <nav>${t.cells.map(c=>qs.find(q=>q.id===c.q)).filter(Boolean).map(q=>pick(q)).join("")}</nav>
        </article>`).join("")}</div>`
}

function extras(q) {
    return (q.hidden || q.model || q.method || q.prerequisite ? button("clue","破题线索") : "") +
        (q.reference ? button("ref","深圳中考同型") : "") + (q.variant ? button("variant","当堂变式","action") : "")
}

function distribution(q, full=false) {
    const chip = (label, id, title) => `<span class="chip">${label} ${tally(id,title,q.id)}</span>`
    if (q.objective) {
        const top = q.answers.slice(0,full ? undefined : 3)
        return top.map(x=>chip(`<span>${x.text}</span>`,x.group,q.label+" · 该项错答")).join("")
    }
    const causes = q.causes.filter(x=>full || ["局部失误","规范扣分","方法问题"].includes(x.label))
    const first = full ? q.ladder : [...q.ladder].sort((a,b)=>groupSize(b.group)-groupSize(a.group)).slice(0,2)
    return causes.map(x=>chip(x.label,x.group,x.label)).join("") +
        first.map(x=>chip(`第${x.number}步首失`,x.group,`第 ${x.number} 步首次失分`)).join("")
}

function spotlight(q) {
    if (q.standouts==null) return ""
    const names = lesson.private ? window["classroom"].names(q.standouts) : []
    const brief = names.slice(0,3).map(n=>esc(n.replace(" · ","·"))).join("、")
    return `<div class="spotlight"><b>🌟 本题亮眼</b>　${brief}${names.length>3?" 等":""}
        ${tally(q.standouts,"本题亮眼","!"+q.id)}</div>`
}

function chart(q,answer) {
    const denominator = groupSize(q.lost)
    const bars=q.bars.map((row,i)=>{
        const weight=groupSize(row.group)*100/denominator
        const names=lesson.private?window["classroom"].hopeful(row.group,q.id):[]
        const examples=names.slice(0,2).map(n=>esc(n.replace(" · ","·"))).join("、")
        return `<article><div class="chart-row">
            <b class="option">${row.text}</b>
            <div class="track"><i style="width:${weight}%"></i></div>
            <strong>${weight.toFixed(1)}%</strong>${tally(row.group,q.label+" · 该项错答",q.id)}
            ${lesson.private?`<span class="examples">${examples}${names.length>2?" 等":""}</span>`:""}
            </div>${row.reason && q.segment==="choice"?`<div class="hint">易错点　${row.reason}</div>`:""}</article>`
    }).join("")
    const other=q.answers.filter(x=>x.folded)
    const tail=q.compact.map(x=>`<span>${x.text} ${tally(x.group,q.label+" · "+x.text,q.id)}</span>`).join("")
    return `<div class="chart ${lesson.private?"named":""}">
        <div class="chart-title"><h2>错解分布</h2>
            <span>占失分 ${tally(q.lost,q.label+" · 失分",q.id)} 的比例</span>
            ${q.answer?button("answer",answer?"收起答案":"显答案","action"):""}</div>
        ${answer?`<div class="correct">正确答案　${q.answer}　答对 ${tally(q.correct,"本题答对")}</div>`:""}
        <div class="bars">${bars}</div>
        ${other.length||tail?`<div class="chart-tail">${other.length?
            button("other",`其他 ${other.length} 种错答（共 ${groupSize(q.other)} 人）`):""}${tail}</div>`:""}
        ${q.segment==="choice"?spotlight(q):""}</div>`
}

function diagnosis(q, answer) {
    const explain = q.cause ? `${esc(q.cause)} ${tally(q.causeGroup,q.cause,q.id)}` : esc(q.tip)
    const reveal = q.answer ? button("answer",answer?"收起答案":"显答案","action") : ""
    const more = !q.objective && (q.causes.length || q.ladder.length)
    return `<div class="reading">${answer ? `<div class="rich"><b>参考答案　</b>${q.answer}</div>` : stem(q)}</div>
        <section class="diagnostic">
        <div class="metrics"><strong>得分率 ${q.rate}%</strong>
        <span>失分 ${tally(q.lost,q.label+" · 失分",q.id)}</span>
        ${q.objective?"":distribution(q)}${more ? button("detail","完整诊断") : ""}
        ${q.objective?`<span class="grow"></span>${extras(q)}${reveal}`:""}</div>
        ${q.objective?"":`<div class="bottom"><div class="cue">${answer ? esc(q.tip) : explain}</div>
        ${!q.steps.length ? extras(q) : ""}${reveal}</div>`}
        ${spotlight(q)}</section>`
}

function stepCard(q, i) {
    const s=q.steps[i]
    return `<div class="reading"><div class="step-card"><div class="step-index">第 ${i+1} / ${q.steps.length} 步　
        ${s.points==null?"":`<strong>${s.points} 分</strong>`}</div>
        <h2>${s.goal}</h2>
        ${s.writing ? `<div><b>规范写法　</b>${s.writing}</div>` : ""}
        ${s.red ? `<div class="red"><b>扣分红线　</b>${s.red}</div>` : ""}</div></div>
        <div class="reminder">${esc(q.tip)}</div>
        <div class="bottom">${i ? button("lastStep","上一步") : ""}
        ${i+1<q.steps.length ? button("step","揭示下一步","action") : q.answer ? button("solution","参考答案") : ""}
        <span class="grow"></span>${extras(q)}</div>`
}

function exercise(q, answer) {
    const v = q.variant
    return `<div class="practice"><div class="rich">${answer ? v.answer : v.stem}</div>
        <div class="bottom">${[1,2,3].map(n=>button("time"+n,n+" 分钟")).join("")}
        <button data-act="pause" id="clock">00:00</button><span class="grow"></span>
        ${button("solution",answer?"返回变式":"显答案","action")}</div></div>`
}
