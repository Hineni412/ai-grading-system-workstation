// 版式 B「学生 × 主题矩阵」与 C「两栏联动」。合成数据，主题归类为手工示意。
window.CAUSE_RENDERERS = window.CAUSE_RENDERERS || {}

;(() => {
  const H = () => window.CAUSE_HELPERS

  // ---------- B：学生 × 主题矩阵 ----------
  window.CAUSE_RENDERERS.B = (m, state) => {
    const D = window.CAUSE_DATA
    const top = [...m.themes].sort((a, b) => b.members.length - a.members.length).slice(0, 10)
    const cols = []
    for (const cat of D.categories) {
      const inCat = top.filter(t => t.cat === cat)
      if (inCat.length) cols.push({ cat, themes: inCat })
    }
    const pool = [...m.profiles.values()].filter(p => p.themes.length > 0)
    const rows = (state.bAll ? pool : pool.filter(p => p.repeated.length > 0))
      .sort((a, b) => b.repeated.length - a.repeated.length || a.sid - b.sid)
    const cap = !state.bAll && rows.length === 0
    const head1 = cols.map(c => `<th class="catcol" colspan="${c.themes.length}">${c.cat}</th>`).join('')
    const head2 = cols.flatMap(c => c.themes).map(t =>
      `<th title="${H().esc(t.name)}">${H().esc(t.name)}<br><small>${t.members.length} 人</small></th>`).join('')
    const body = rows.map(p => {
      const s = D.students[p.sid - 1]
      const cells = cols.flatMap(c => c.themes).map(t => {
        const qids = t.perStudent.get(p.sid) || []
        if (!qids.length) return '<td class="cell"></td>'
        const hits = t.earlierHits.get(p.sid) || []
        const cross = hits.length
          ? `<span class="dot" title="${hits.map(e => `${e.exam} ${e.qid}`).join('、')}也犯过">●</span>`
          : ''
        return `<td class="cell c${Math.min(3, qids.length)}" data-sid="${p.sid}" data-tid="${t.id}" title="${qids.join('、')}">${qids.length} 题${cross}</td>`
      }).join('')
      const badge = p.repeated.length ? `<span class="badge repeat">反复 ${p.repeated.length} 主题</span>` : ''
      return `<tr><th>${H().esc(s.name)}<small> ${s.cls}</small> ${badge}</th>${cells}</tr>`
    }).join('')

    let panel = ''
    if (state.bCell) {
      const { sid, tid } = state.bCell
      const t = m.themes.find(x => x.id === tid)
      const s = D.students[sid - 1]
      const qids = t ? (t.perStudent.get(sid) || []) : []
      const items = qids.map(qid =>
        `<div class="qline"><b>${qid}</b><span>${H().esc(H().originFor(t, qid))}</span></div>`).join('')
      const hits2 = t ? (t.earlierHits.get(sid) || []) : []
      const cross = hits2.length
        ? ` <span class="badge cross">${hits2.map(e => `${H().shortExam(e.exam)}也错`).join('、')}</span>`
        : ''
      panel = `<div class="matrix-side"><b>${H().esc(s.name)}</b>（${s.cls}）× <b>${H().esc(t.name)}</b>${cross}
        <div class="sub">本场涉及 ${qids.length} 题${qids.length >= 2 ? '，属“反复犯”' : ''}</div>${items}</div>`
    }

    return `
      <p class="caption">${H().CAPTION} 行＝学生，列＝按大类归组的常见主题（前 10）；格内为本场题数，● 表示此前考试也犯过；颜色越深题数越多。</p>
      <section class="panel">
        <div class="seg" role="group" aria-label="学生范围">
          <button data-btoggle="repeat" class="${state.bAll ? '' : 'on'}">只看反复的学生</button>
          <button data-btoggle="all" class="${state.bAll ? 'on' : ''}">全部有错的学生</button>
        </div>
        ${cap ? '<p class="sub">当前范围没有反复犯错的学生。</p>' : ''}
        <div class="matrix-wrap"><table class="matrix">
          <thead><tr><th></th>${head1}</tr><tr><th>学生＼主题</th>${head2}</tr></thead>
          <tbody>${body}</tbody>
        </table></div>
        ${panel}
      </section>`
  }

  // ---------- C：两栏联动 ----------
  window.CAUSE_RENDERERS.C = (m, state) => {
    const D = window.CAUSE_DATA
    const mode = state.cMode || 'theme'

    let left = ''
    if (mode === 'theme') {
      left = D.categories.map(cat => {
        const inCat = m.themes.filter(t => t.cat === cat)
        const total = new Set(inCat.flatMap(t => t.members)).size
        const items = inCat.map(t =>
          `<button class="tbtn ${state.cSel === t.id ? 'on' : ''}" data-csel="${t.id}">${H().esc(t.name)}<span class="cnt">${t.members.length} 人</span></button>`).join('')
        return `<details ${inCat.some(t => t.id === state.cSel) ? 'open' : ''}>
          <summary>${cat} <small>${inCat.length} 主题 · ${total} 人</small></summary>${items}</details>`
      }).join('')
    } else {
      const pool = [...m.profiles.values()].filter(p => p.themes.length > 0)
        .sort((a, b) => b.repeated.length - a.repeated.length || a.sid - b.sid)
      left = pool.map(p => {
        const s = D.students[p.sid - 1]
        const badge = p.repeated.length ? `<span class="badge repeat">${p.repeated.length}</span>` : ''
        return `<div class="stu-item ${state.cStu === p.sid ? 'on' : ''}" data-cstu="${p.sid}">
          <span>${H().esc(s.name)}<small> ${s.cls}</small></span>${badge}</div>`
      }).join('')
    }

    let right = '<div class="detail panel"><p class="sub">左侧选择主题或学生查看明细。</p></div>'
    if (mode === 'theme' && state.cSel) {
      const t = m.themes.find(x => x.id === state.cSel)
      if (t) {
        const badges = H().themeBadges(t)
        const qlines = t.qs.map(q =>
          `<div class="qline"><b>${q.qid}</b><span>${q.members.length} 人</span><small>${H().esc(H().originFor(t, q.qid))}</small></div>`).join('')
        const origs = t.origins.map(o =>
          `<div class="qline"><b>表现</b><span>${H().esc(o.name)}</span><small>${o.parts.map(p => `${p.qid} · ${p.n} 人`).join('，')}</small></div>`).join('')
        const repeat = t.repeated.size ? [...t.repeated].map(sid => {
          const s = D.students[sid - 1]
          const x = t.earlierHits.has(sid) ? 'xr' : 'rp'
          return `<span class="s ${x}">${H().esc(s.name)} ${H().studentBadges(t, sid)}</span>`
        }).join('') : ''
        const once = t.members.filter(sid => !t.repeated.has(sid))
        const earlierLine = t.earlier.length
          ? `；以前考试：${t.earlier.map(e => `${e.exam} ${e.qid} · ${e.sids.filter(s => new Set(t.members).has(s)).length} 人本场也错`).join('，')}${t.earlierOnly.length ? `，另 ${t.earlierOnly.length} 人本场未再错` : ''}`
          : ''
        right = `<div class="detail panel">
          <h3>${H().esc(t.name)} <span class="badge cat">${t.cat}</span>${badges}</h3>
          <p class="sub">${t.members.length} 人失分 · 涉及 ${t.qs.length} 题 · 反复 ${t.repeated.size} 人（本场多题 ${t.withinIds.length} · 以前也错 ${t.crossIds.length}，可重叠${earlierLine}）</p>
          ${qlines}
          <div class="sub" style="margin:8px 0 4px">具体表现（原始错法名）</div>${origs}
          <div class="sub" style="margin:8px 0 4px">学生</div>
          <div class="stu-line">${repeat || '本场无反复'}</div>
          ${once.length ? `<details><summary class="sub">只出现 1 次 ${once.length} 人</summary><div class="stu-line">${once.map(sid => `<span class="s">${H().esc(D.students[sid - 1].name)}</span>`).join('')}</div></details>` : ''}
        </div>`
      }
    } else if (mode === 'student' && state.cStu) {
      const p = m.profiles.get(state.cStu)
      const s = D.students[state.cStu - 1]
      if (p) {
        const items = p.themes.map(x => {
          const t = x.theme
          const ql = x.qids.map(q => `${q}（${H().esc(H().originFor(t, q))}）`).join('、')
          const el = x.earlier.map(e => `${e.exam}${e.qid}`).join('、')
          const b = []
          if (x.qids.length >= 2) b.push(`<span class="badge repeat">本场 ${x.qids.length} 题</span>`)
          if (x.cross) b.push(`<span class="badge cross">${x.earlier.length >= 2 ? '前两场都错' : `${H().shortExam(x.earlier[0].exam)}也错`}</span>`)
          return `<div class="qline"><b>${H().esc(t.name)}</b><span class="badge cat">${t.cat}</span>${b.join('')}
            <small>${ql}${el ? `；以前：${el}` : ''}</small></div>`
        }).join('')
        right = `<div class="detail panel">
          <h3>${H().esc(s.name)} <span class="badge cat">${s.cls}</span></h3>
          <p class="sub">本场涉及 ${p.themes.length} 个主题，其中反复 ${p.repeated.length} 个。</p>
          ${items}</div>`
      }
    }

    return `
      <p class="caption">${H().CAPTION} 左栏可切换按错法或按学生浏览；右栏随选择联动。</p>
      <div class="layout-c">
        <div class="panel">
          <div class="seg" role="group" aria-label="浏览方式">
            <button data-cmode="theme" class="${mode === 'theme' ? 'on' : ''}">按错法</button>
            <button data-cmode="student" class="${mode === 'student' ? 'on' : ''}">按学生</button>
          </div>
          <div class="tree">${left}</div>
        </div>
        ${right}
      </div>`
  }
})()
