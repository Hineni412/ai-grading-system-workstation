// Only the classroom export embeds this script and the corresponding data.
function groupNames(id) {
    return lesson.groups[id].people.map(i => lesson.audience.roster[i])
}

function compareCases(a, b) {
    return (b.loss?.score ?? -1) - (a.loss?.score ?? -1) ||
        Number(b.local) - Number(a.local) || b.profile.total - a.profile.total
}

function memberCase(i, scope) {
    const {profiles, roster, losses, topicCases} = lesson.audience
    const profile = profiles[i]
    const ids = scope.startsWith("@") ? (topicCases[Number(scope.slice(1))][i] || []) : [scope]
    const cases = ids.map(id => {
        const loss = losses[id]?.[i]
        const local = ["局部失误", "规范扣分"].includes(loss?.tag)
        const near = !!loss && !loss.blank && (loss.partial || local)
        const hopeful = !!loss && !loss.blank && (near || profile.topHalf)
        return {profile, name:roster[i], loss, local, near, hopeful, id}
    })
    // A recurring student is counted once, using the strongest qualifying attempt.
    return cases.sort((a,b) => Number(b.hopeful)-Number(a.hopeful) ||
        Number(b.near)-Number(a.near) || compareCases(a,b))[0]
}

let directory = null
function openDirectory(node) {
    const {id, label} = node.dataset
    const standout = node.dataset.scope.startsWith("!") ? node.dataset.scope.slice(1) : ""
    const scope = standout ? "" : node.dataset.scope
    const rows = lesson.groups[id].people.map(i => ({
        ...memberCase(i,scope), merit:standout ? lesson.audience.standoutRates[standout][i] : null
    }))
    if (scope) rows.sort(compareCases)
    const classes = [...new Set(rows.map(r => r.profile.cls))].sort((a,b)=>a.localeCompare(b,"zh-CN",{numeric:true}))
    directory = {rows, classes, cls:"", label, scope, mode:scope ? "hope" : "all"}
    popup(`${label} · ${rows.length} 人`, "")
    filterDirectory()
}

function filterDirectory() {
    const d = directory
    const rows = d.rows.filter(r => !d.cls || r.profile.cls === d.cls)
    const hope = rows.filter(r => r.hopeful)
    const near = rows.filter(r => r.near)
    const fallback = d.scope && !hope.length
    if (fallback || (d.mode === "near" && !near.length)) d.mode = "all"
    const pill = (action, id, label, active) =>
        `<button data-act="${action}" data-id="${esc(id)}" aria-pressed="${active}">${esc(label)}</button>`
    const classList = d.classes.length <= 1 ? "" : `<div class="filters">
        ${pill("cls","","全部班",!d.cls)}${d.classes.map(c=>pill("cls",c,c,c===d.cls)).join("")}</div>`
    const controls = !d.scope ? "" : `<div class="filters">
        ${pill("filter","hope",`⭐ 有希望做对 (${hope.length}人)`,d.mode==="hope")}
        ${near.length ? pill("filter","near",`差一步 / 局部失误 (${near.length}人)`,d.mode==="near") : ""}
        ${pill("filter","all",`全部名单 (${rows.length}人)`,d.mode==="all")}</div>`
    const members = d.mode === "hope" ? hope : d.mode === "near" ? near : rows
    const entries = members.map(r => {
        const x = r.loss
        const tag = {"局部失误":"算错","规范扣分":"规范","方法问题":"方法","空白":"空白"}[x?.tag]
        const number = d.scope.startsWith("@") && x ? `${qNumber(r.id)}题 · ` : ""
        const note = x ? `${number}${x.score}/${x.max}分${tag ? " · "+tag : ""}` : `总分${r.profile.total}`
        const merit=r.merit==null ? "" :
            `总分${Math.round(r.profile.rate)}% → 本题${r.merit===100?"满分":Math.round(r.merit)+"%"}`
        return `<div class="person"><b>${esc(r.name)}</b>${merit||d.scope ? `<small>${esc(merit||note)}</small>` : ""}</div>`
    })
    el("contents").innerHTML = `<div class="filter-bar">${controls}${classList}
        ${fallback ? "<p>这组暂时没有符合条件的同学，已显示全部名单。</p>" : ""}</div>
        <div class="people">${entries.join("")}</div>`
    el("contents").scrollTop = 0
}

window["classroom"] = {
    names:groupNames,
    hopeful(id,qid) {
        return lesson.groups[id].people.map(i=>memberCase(i,qid))
            .filter(r=>r.hopeful).sort(compareCases).map(r=>r.name)
    },
    open:openDirectory,
    select(key,id) {
        if (key === "cls") {
            directory.cls = id
            directory.mode = directory.scope ? "hope" : "all"
        } else directory.mode = id
        filterDirectory()
    }
}
