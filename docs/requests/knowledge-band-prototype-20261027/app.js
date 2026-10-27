(() => {
  const P = window.PROTO
  const $ = id => document.getElementById(id)
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c])
  const pct = r => `${Math.round(r * 100)}%`
  const CAPTION = '数据为合成；得分率是本次考试表现，不是掌握度；分数段按总分得分率；人数单位为“人”。'

  // 每个题型、每个分数段：人数与“本段学生得分 ÷ 本段学生满分”。
  const stats = {}
  for (const t of P.types) {
    const row = {}
    let points = 0
    let count = 0
    for (const b of P.bands) {
      const members = P.students.filter(s => s.band === b.key)
      const earned = members.reduce((sum, s) => sum + s.scores[t.id], 0)
      row[b.key] = { n: members.length, rate: members.length ? earned / (members.length * t.max) : 0 }
      points += earned
      count += members.length
    }
    row.all = { n: count, rate: count ? points / (count * t.max) : 0 }
    stats[t.id] = row
  }
  const bandLabel = key => P.bands.find(b => b.key === key).label
  const typeOf = id => P.types.find(t => t.id === id)
  const membersOf = key => P.students.filter(s => s.band === key)

  const VARIANTS = [
    { key: 'A', label: 'A · 热力表', render: renderA },
    { key: 'B', label: 'B · 差距条', render: renderB },
    { key: 'C', label: 'C · 按分数段看先补什么', render: renderC },
  ]
  const state = { variant: 'A', cell: null, sort: 'gap', band: 'excellent', open: null }

  function currentVariant() {
    const asked = new URLSearchParams(location.search).get('variant')
    return VARIANTS.some(v => v.key === asked) ? asked : 'A'
  }
  function setVariant(key) {
    state.variant = key
    state.cell = null
    state.open = null
    history.replaceState(null, '', `?variant=${key}`)
    render()
  }
  function stepVariant(delta) {
    const index = VARIANTS.findIndex(v => v.key === state.variant)
    setVariant(VARIANTS[(index + delta + VARIANTS.length) % VARIANTS.length].key)
  }

  // ---------- A：热力表 ----------
  function heatColor(rate) {
    return `hsl(${Math.round(4 + rate * 136)} 45% ${Math.round(88 - rate * 6)}%)`
  }
  function renderA() {
    const rows = [...P.types].sort((a, b) => stats[a.id].all.rate - stats[b.id].all.rate)
    const head = P.bands.map(b => `<th>${b.label}<small>${membersOf(b.key).length} 人 · ${b.rule.replace('总分得分率 ', '')}</small></th>`).join('')
    const body = rows.map(t => {
      const cells = P.bands.map(b => {
        const c = stats[t.id][b.key]
        if (c.n < 3) return `<td class="cell few" title="${b.label}段只有 ${c.n} 人，不作判断">—<small>人数少</small></td>`
        const sel = state.cell && state.cell.type === t.id && state.cell.band === b.key ? ' is-sel' : ''
        return `<td class="cell${sel}" style="background:${heatColor(c.rate)}" data-type="${t.id}" data-band="${b.key}" title="${esc(t.name)} · ${b.label}段 ${c.n} 人">${pct(c.rate)}</td>`
      }).join('')
      return `<tr><td class="name">${esc(t.name)}<br><small class="meta">题号 ${t.numbers} · 满分 ${t.max}</small></td>${cells}<td class="cell" style="background:${heatColor(stats[t.id].all.rate)};cursor:default">${pct(stats[t.id].all.rate)}</td></tr>`
    }).join('')
    const sel = state.cell ? sideA(state.cell.type, state.cell.band) : '<p class="meta">点一个格子，看这一段学生在该题型的得分率。</p>'
    return `<div class="layout-a"><section class="panel">
      <p class="caption">${CAPTION} 行按全班得分率从低到高排列；点格子查看该分数段学生。</p>
      <table class="heat"><thead><tr><th>题型</th>${head}<th>全班<small>${P.students.length} 人</small></th></tr></thead><tbody>${body}</tbody></table>
    </section><aside class="side" id="side">${sel}</aside></div>`
  }
  function sideA(typeId, bandKey) {
    const t = typeOf(typeId)
    const members = membersOf(bandKey)
      .map(s => ({ s, rate: s.scores[typeId] / t.max }))
      .sort((a, b) => b.rate - a.rate || a.s.id - b.s.id)
    return `<h3>${bandLabel(bandKey)}段 · ${esc(t.name)}</h3>
      <p class="qnums">题号 ${t.numbers} · 满分 ${t.max} 分 · ${members.length} 人</p>
      <ul class="students">${members.map(({ s, rate }) =>
        `<li><span>${s.name}（总分率 ${pct(s.totalRate)}）</span><span class="rate">${s.scores[typeId]}/${t.max} · ${pct(rate)}</span></li>`).join('')}</ul>`
  }

  // ---------- B：差距条 ----------
  const BAND_COLORS = { excellent: '#16665e', good: '#3b9e90', pass: '#e0a92e', weak: '#e07b39', low: '#b91c1c' }
  function renderB() {
    // 差距＝优秀段减“人数 ≥3 的最低分数段”；<3 人段画空心灰点、不计入差距与标签。
    const lowUsable = [...P.bands].reverse().find(b => membersOf(b.key).length >= 3)
    const rows = [...P.types].map(t => ({
      t,
      gap: lowUsable ? stats[t.id].excellent.rate - stats[t.id][lowUsable.key].rate : 0,
      all: stats[t.id].all.rate,
    })).sort((a, b) => state.sort === 'gap' ? b.gap - a.gap : a.all - b.all)
    const legend = P.bands.map(b =>
      `<span><i style="background:${BAND_COLORS[b.key]}"></i>${b.label} · ${membersOf(b.key).length} 人${membersOf(b.key).length < 3 ? '（人数少）' : ''}</span>`).join('')
    const gapLabel = lowUsable ? `（优秀−${lowUsable.label}）` : ''
    const body = rows.map(({ t, gap, all }) => {
      const tags = []
      if (all < 0.6) tags.push('<span class="tag weak">全班都弱</span>')
      if (gap >= 0.35) tags.push('<span class="tag split">分层明显</span>')
      const dots = P.bands.map(b => ({
        x: stats[t.id][b.key].rate, color: BAND_COLORS[b.key], label: b.label,
        small: membersOf(b.key).length < 3 }))
      const line = dots.map(d => `${(d.x * 100).toFixed(1)},20`).join(' ')
      const dotsHtml = dots.map(d => `<span class="dot${d.small ? ' hollow' : ''}" style="left:${(d.x * 100).toFixed(1)}%;${d.small ? `border-color:${d.color}` : `background:${d.color}`}" title="${d.label} ${pct(d.x)}${d.small ? '（人数少）' : ''}"></span>`).join('')
      return `<div class="gap-row">
        <div class="tname">${esc(t.name)}<small>题号 ${t.numbers} · 满分 ${t.max}</small></div>
        <div class="gap-track"><svg class="gap" viewBox="0 0 100 40" preserveAspectRatio="none" aria-hidden="true">
          <line x1="0" y1="20" x2="100" y2="20" stroke="#dfe3da" stroke-width="1" />
          <polyline points="${line}" fill="none" stroke="#9aa5a0" stroke-width="1" vector-effect="non-scaling-stroke" />
        </svg>${dotsHtml}</div>
        <div class="gap-tags">差 ${Math.round(gap * 100)} 点${gapLabel} ${tags.join('')}</div>
      </div>`
    }).join('')
    return `<section class="panel">
      <p class="caption">${CAPTION} 每行一个题型，圆点从左到右按得分率位置，不按分数段顺序；空心点表示该段人数少，不计入差距与标签。</p>
      <div class="sort-toggle" role="group" aria-label="排序">
        <button type="button" data-sort="gap" class="${state.sort === 'gap' ? 'on' : ''}">按差距</button>
        <button type="button" data-sort="all" class="${state.sort === 'all' ? 'on' : ''}">按全班</button>
      </div>
      <div class="legend">${legend}</div>
      ${body}
    </section>`
  }

  // ---------- C：按分数段看先补什么 ----------
  function renderC() {
    const band = P.bands.find(b => b.key === state.band)
    const usable = P.types.filter(t => stats[t.id][band.key].n >= 3)
    const rows = [...usable].sort((a, b) => stats[a.id][band.key].rate - stats[b.id][band.key].rate)
    const top = rows.slice(0, 3).map(t => t.name)
    const advice = usable.length
      ? `这一段最该先补：${top.join('、')}。`
      : `本段只有 ${membersOf(band.key).length} 人（人数少），不作“先补什么”判断。`
    const tabs = P.bands.map(b =>
      `<button type="button" data-band="${b.key}" class="${state.band === b.key ? 'on' : ''}">${b.label} · ${membersOf(b.key).length} 人</button>`).join('')
    const body = rows.length ? rows.map(t => {
      const rate = stats[t.id][band.key].rate
      const all = stats[t.id].all.rate
      const open = state.open === t.id
      const members = open
        ? membersOf(band.key).map(s => ({ s, r: s.scores[t.id] / t.max })).sort((a, b) => b.r - a.r || a.s.id - b.s.id)
        : []
      return `<div class="fix-row">
        <div class="fix-head">
          <button type="button" data-open="${t.id}">${open ? '▾' : '▸'} ${esc(t.name)} <small class="meta">题号 ${t.numbers} · 满分 ${t.max}</small></button>
          <span class="rate">${band.label} ${pct(rate)} · 全班 ${pct(all)}</span>
        </div>
        <div class="fix-bar"><i style="width:${rate * 100}%"></i><u style="left:${all * 100}%" title="全班得分率 ${pct(all)}"></u></div>
        ${open ? `<div class="fix-students">${members.map(({ s, r }) => `<span>${s.name} <span class="rate">${s.scores[t.id]}/${t.max} · ${pct(r)}</span></span>`).join('')}</div>` : ''}
      </div>`
    }).join('') : '<p class="hint">本段人数过少，不列出排序。</p>'
    return `<section class="panel">
      <p class="caption">${CAPTION} 按本段得分率从低到高排，细黑线是全班得分率。</p>
      <div class="band-tabs" role="group" aria-label="分数段">${tabs}</div>
      <p class="advice">${advice}</p>
      ${body}
    </section>`
  }

  function render() {
    const variant = VARIANTS.find(v => v.key === state.variant)
    $('meta').textContent = `${P.exam} · ${P.className} · ${P.students.length} 人 · ${P.types.length} 个题型 · 满分 ${P.full} 分`
    $('variant-label').textContent = variant.label
    $('view').innerHTML = variant.render()
  }

  document.addEventListener('click', e => {
    const el = e.target.closest('td.cell[data-type],[data-sort],[data-band],[data-open]')
    if (!el) return
    if (el.dataset.type && el.dataset.band) {
      const same = state.cell && state.cell.type === el.dataset.type && state.cell.band === el.dataset.band
      state.cell = same ? null : { type: el.dataset.type, band: el.dataset.band }
    } else if (el.dataset.sort) {
      state.sort = el.dataset.sort
    } else if (el.dataset.band) {
      state.band = el.dataset.band
      state.open = null
    } else if (el.dataset.open) {
      state.open = state.open === el.dataset.open ? null : el.dataset.open
    }
    render()
  })
  $('prev-variant').addEventListener('click', () => stepVariant(-1))
  $('next-variant').addEventListener('click', () => stepVariant(1))
  document.addEventListener('keydown', e => {
    if (e.target.closest('input,select,textarea')) return
    if (e.key === 'ArrowLeft') stepVariant(-1)
    else if (e.key === 'ArrowRight') stepVariant(1)
  })
  state.variant = currentVariant()
  render()
})()
