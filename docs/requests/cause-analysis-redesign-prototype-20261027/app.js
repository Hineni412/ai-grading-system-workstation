// 错因分析重设计原型：共享模型 + 版式 A「报告式」+ 切换器。
(() => {
  const D = window.CAUSE_DATA
  const R = window.CAUSE_RENDERERS

  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]))
  const CAPTION = '合成数据；人数为去重学生数；「反复」＝同一学生同一主题出现在本场 ≥2 题（本场多题）或以前考试也错过（以前也错），两项可重叠计同一人；只含数学与单位错误、过程与表达缺项两类错因；失分点数不归给错法；主题由 AI 整理时归类（原型为手工示意）。'

  const state = { variant: 'A', scope: '', aOpen: null, bAll: false, bCell: null, cMode: 'theme', cSel: 't02', cStu: null }

  const shortExam = name => String(name).replace('（合成）', '').replace('测验', '')

  function themeBadges(t) {
    const out = []
    if (t.qs.length >= 2) out.push(`<span class="badge repeat">本场 ${t.qs.length} 题</span>`)
    if (t.earlier.length) out.push('<span class="badge cross">以前考试也出现</span>')
    return out.join('')
  }

  // 学生级徽标：本场 N 题 / 某场也错 / 前两场都错。
  function studentBadges(t, sid) {
    const out = []
    const qn = (t.perStudent.get(sid) || []).length
    if (qn >= 2) out.push(`<span class="badge repeat">本场 ${qn} 题</span>`)
    const hits = t.earlierHits.get(sid) || []
    if (hits.length >= 2) out.push('<span class="badge cross">前两场都错</span>')
    else if (hits.length === 1) out.push(`<span class="badge cross">${shortExam(hits[0].exam)}也错</span>`)
    return out.join('')
  }

  function originFor(t, qid) {
    const o = t.origins.find(x => x.parts.some(p => p.qid === qid))
    return o ? o.name : t.name
  }

  // 班级过滤后的派生数据。
  function buildModel(scope) {
    const inScope = id => !scope || D.students[id - 1].cls === scope
    const themes = D.themes.map(t => {
      const qs = t.questions.map(q => ({ qid: q.qid, n: q.n, members: q.members.filter(inScope) }))
      const memberSet = new Set(qs.flatMap(q => q.members))
      const perStudent = new Map()
      for (const q of qs) for (const sid of q.members) {
        const arr = perStudent.get(sid) || []; arr.push(q.qid); perStudent.set(sid, arr)
      }
      const repeatIds = [...perStudent].filter(([, q]) => q.length >= 2).map(([s]) => s)
      const earlier = t.earlier.map(e => ({ ...e, sids: e.sids.filter(inScope) }))
      const earlierSids = new Set(earlier.flatMap(e => e.sids))
      const crossIds = [...memberSet].filter(sid => earlierSids.has(sid))
      const earlierHits = new Map() // 成员 sid → 该生以前考试出现明细
      for (const e of earlier) for (const sid of e.sids) {
        if (!memberSet.has(sid)) continue
        const arr = earlierHits.get(sid) || []; arr.push(e); earlierHits.set(sid, arr)
      }
      const earlierOnly = [...earlierSids].filter(sid => !memberSet.has(sid))
      const repeated = new Set([...repeatIds, ...crossIds])
      return {
        ...t, qs, members: [...memberSet], perStudent, earlier, earlierHits,
        earlierOnly, crossIds, withinIds: repeatIds, repeated,
      }
    })
    const profiles = new Map()
    for (const t of themes) for (const [sid, qids] of t.perStudent) {
      const p = profiles.get(sid) || { sid, themes: [] }
      p.themes.push({
        theme: t, qids, cross: t.earlierHits.has(sid),
        earlier: t.earlierHits.get(sid) || [],
      })
      profiles.set(sid, p)
    }
    for (const p of profiles.values()) {
      p.repeated = p.themes.filter(x => x.qids.length >= 2 || x.cross)
      p.crossCount = p.themes.filter(x => x.cross).length
      p.withinCount = p.themes.filter(x => x.qids.length >= 2).length
    }
    return { themes, profiles, allLost: new Set(themes.flatMap(t => t.members)) }
  }

  window.CAUSE_HELPERS = { esc, CAPTION, themeBadges, originFor, studentBadges, shortExam }

  // ---------- A：报告式 ----------
  function renderA(m) {
    const lostN = m.allLost.size
    const card = (kind, t, line, nText) => {
      const qs = t.qs.slice(0, 4).map(q => `<span class="qchip">${q.qid}</span>`).join('')
      const more = t.qs.length > 4 ? `<span class="qchip">+${t.qs.length - 4}</span>` : ''
      return `<div class="focus-card"><div class="k">${kind}</div>
        <h3>${esc(t.name)} <span class="badge cat">${t.cat}</span></h3>
        <div class="n">${nText}<small> / ${lostN} 人失分</small></div>
        <div>${qs}${more} <span class="badge repeat">反复 ${t.repeated.size} 人</span></div>
        <p>代表表现：${esc(t.origins[0] ? t.origins[0].name : t.name)}。${line}</p></div>`
    }
    const byMembers = [...m.themes].sort((a, b) => b.members.length - a.members.length)
    const byRepeat = [...m.themes].sort((a, b) => b.repeated.size - a.repeated.size)
    const cross = m.themes.filter(t => t.crossIds.length).sort((a, b) => b.crossIds.length - a.crossIds.length)
    // 三张卡片是三种洞察，优先选不同主题；同类榜首时退回首名。
    const used = new Set()
    const pickCard = (list) => { const t = list.find(x => !used.has(x.id)) || list[0]; used.add(t.id); return t }
    const c1 = pickCard(byMembers)
    const c2 = pickCard(byRepeat)
    const c3 = cross.length ? pickCard(cross) : null
    const focus = `<div class="focus-row">
      ${card('最普遍', c1, '本场涉及学生最多。', c1.members.length)}
      ${card('最多人反复', c2, '同一主题在本场多题出现或以前也错。', c2.repeated.size)}
      ${c3 ? card('跨场仍在犯', c3, `${c3.earlier.map(e => e.exam).join('、')}中也出现。`, `以前也错 ${c3.crossIds.length}`) : ''}
    </div>`

    const secs = D.categories.map(cat => {
      const inCat = m.themes.filter(t => t.cat === cat)
      const total = new Set(inCat.flatMap(t => t.members)).size
      if (!inCat.length) return ''
      const max = Math.max(...inCat.map(t => t.members.length), 1)
      const rows = inCat.map(t => {
        const open = state.aOpen === t.id
        const qchips = t.qs.map(q => `<span class="qchip">${q.qid}</span>`).join('')
        let detail = ''
        if (open) {
          const origs = t.origins.map(o =>
            `<div class="orig"><b>表现</b> ${esc(o.name)} <small>${o.parts.map(p => `${p.qid} · ${p.n} 人`).join('，')}</small></div>`).join('')
          const repeat = [...t.repeated].map(sid => {
            const s = D.students[sid - 1]
            const x = t.earlierHits.has(sid) ? 'xr' : 'rp'
            return `<span class="s ${x}">${esc(s.name)} ${studentBadges(t, sid)}</span>`
          }).join('')
          const once = t.members.filter(sid => !t.repeated.has(sid))
          detail = `<div class="theme-detail">${origs}
            <div class="sub" style="margin:6px 0 2px">反复犯错 ${t.repeated.size} 人（本场多题 ${t.withinIds.length} · 以前也错 ${t.crossIds.length}，可重叠）${t.earlierOnly.length ? `；另有 ${t.earlierOnly.length} 人以前错过、本场未再错` : ''}</div>
            <div class="stu-line">${repeat || '无反复学生'}</div>
            ${once.length ? `<details><summary class="sub">只出现 1 次 ${once.length} 人</summary><div class="stu-line">${once.map(sid => `<span class="s">${esc(D.students[sid - 1].name)}</span>`).join('')}</div></details>` : ''}
          </div>`
        }
        return `<div class="theme-row" data-theme="${t.id}">
          <div class="top"><span class="name">${open ? '▾' : '▸'} ${esc(t.name)}</span>
            <span class="badge cat">${t.members.length} 人</span>
            <span class="bar"><i style="width:${Math.round(t.members.length / max * 100)}%"></i></span>
            ${t.repeated.size ? `<span class="badge repeat">反复 ${t.repeated.size} 人</span>` : ''}
            ${themeBadges(t)}
            <span class="meta">${qchips}</span></div>
          ${detail}</div>`
      }).join('')
      return `<div class="cat-sec"><div class="cat-head">${cat}
        <small>${inCat.length} 主题 · ${total} 人</small>
        <span class="bar"><i style="width:${Math.round(total / lostN * 100)}%"></i></span></div>${rows}</div>`
    }).join('')

    const railList = [...m.profiles.values()].filter(p => p.repeated.length > 0)
      .sort((a, b) => b.crossCount - a.crossCount || b.withinCount - a.withinCount || a.sid - b.sid)
    const rail = railList.map(p => {
      const s = D.students[p.sid - 1]
      const chips = p.repeated.map(x =>
        `<span${x.cross ? ' title="以前考试也出现"' : ''}>${esc(x.theme.name)}${x.cross ? ' ●' : ''}</span>`).join('')
      return `<div class="stu"><b>${esc(s.name)}</b><small> ${s.cls} · ${p.repeated.length} 主题反复${p.crossCount ? `（${p.crossCount} 个跨场）` : ''}</small><div class="th">${chips}</div></div>`
    }).join('')

    return `<p class="caption">${CAPTION}</p>
      <div class="layout-a">
        <section class="panel">${focus}<h2 class="exam">${esc(D.exam)} · 错因分析</h2>
          <div class="sub">按错误大类分层，点主题行展开具体表现与学生。</div>${secs}</section>
        <aside class="panel rail"><h3>反复犯错的学生（${railList.length} 人）</h3>
          <div class="sub" style="margin-bottom:6px">同一主题在本场 ≥2 题出现，或以前考试也错过；●＝跨场主题。</div>
          ${rail || '<p class="sub">暂无</p>'}</aside>
      </div>`
  }

  R.A = renderA

  // ---------- 骨架与切换 ----------
  const VARIANTS = [
    { key: 'A', label: 'A ｜ 报告式（重点 + 大类分层 + 反复学生栏）' },
    { key: 'B', label: 'B ｜ 学生 × 主题矩阵' },
    { key: 'C', label: 'C ｜ 两栏联动（按错法 / 按学生）' },
  ]
  const root = document.getElementById('root')
  const bar = document.getElementById('variantBar')
  const scopeSel = document.getElementById('scope')
  for (const c of ['', ...D.classNames]) {
    const o = document.createElement('option')
    o.value = c; o.textContent = c || '全部班级'
    scopeSel.appendChild(o)
  }

  function render() {
    document.title = `${D.exam} · 错因分析原型`
    const m = buildModel(state.scope)
    root.innerHTML = R[state.variant](m, state)
    bar.innerHTML = `<button type="button" data-nav="-1" aria-label="上一版">◀</button>
      <span class="label">${VARIANTS.find(v => v.key === state.variant).label}</span>
      <button type="button" data-nav="1" aria-label="下一版">▶</button>`
    const url = new URL(location.href)
    url.searchParams.set('variant', state.variant)
    history.replaceState(null, '', url)
  }

  function setVariant(v) {
    if (VARIANTS.some(x => x.key === v)) { state.variant = v; render() }
  }
  function stepVariant(d) {
    const i = VARIANTS.findIndex(v => v.key === state.variant)
    setVariant(VARIANTS[(i + d + VARIANTS.length) % VARIANTS.length].key)
  }

  bar.addEventListener('click', e => {
    const nav = e.target.closest('[data-nav]')
    if (nav) stepVariant(Number(nav.dataset.nav))
  })
  scopeSel.addEventListener('change', () => { state.scope = scopeSel.value; render() })
  document.addEventListener('keydown', e => {
    if (/INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return
    if (e.key === 'ArrowLeft') stepVariant(-1)
    if (e.key === 'ArrowRight') stepVariant(1)
  })
  root.addEventListener('click', e => {
    const tr = e.target.closest('[data-theme]')
    if (tr) { state.aOpen = state.aOpen === tr.dataset.theme ? null : tr.dataset.theme; render(); return }
    const cell = e.target.closest('td.cell[data-sid]')
    if (cell && cell.dataset.sid) { state.bCell = { sid: Number(cell.dataset.sid), tid: cell.dataset.tid }; render(); return }
    const bt = e.target.closest('[data-btoggle]')
    if (bt) { state.bAll = bt.dataset.btoggle === 'all'; state.bCell = null; render(); return }
    const cm = e.target.closest('[data-cmode]')
    if (cm) { state.cMode = cm.dataset.cmode; render(); return }
    const cs = e.target.closest('[data-csel]')
    if (cs) { state.cSel = cs.dataset.csel; render(); return }
    const ct = e.target.closest('[data-cstu]')
    if (ct) { state.cStu = Number(ct.dataset.cstu); render(); return }
  })

  setVariant(new URLSearchParams(location.search).get('variant') || 'A')
})()
