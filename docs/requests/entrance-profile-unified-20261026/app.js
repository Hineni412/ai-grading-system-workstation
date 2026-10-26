(() => {
  const P = window.PREVIEW
  const $ = id => document.getElementById(id)
  const FORMS = { 选: '选择', 填: '填空', 解: '解答' }
  const STATE_TEXT = { learned: '已学', partial: '含后续内容', unlearned: '未学' }
  const COLORS = { g7u: '#93c5fd', g7l: '#60a5fa', g8u: '#2563eb', g8l: '#a78bfa', g9u: '#f59e0b', g9l: '#ef4444' }
  const order = Object.fromEntries(P.volumes.map(v => [v.id, v.order]))
  const vlabel = Object.fromEntries(P.volumes.map(v => [v.id, v.label]))
  const S = { sample: 3, sem: 3, type: null, year: null, filter: 'all', all: false, tab: 'bank', answer: false }
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c])
  const posKey = p => ({ 选: 0, 填: 1, 解: 2 })[p[0]] * 100 + Number(p.slice(1))
  const fullPos = p => `${FORMS[p[0]]}第${p.slice(1)}题`

  function stateOf(vols) {
    const os = vols.map(v => order[v])
    if (Math.max(...os) <= S.sem) return 'learned'
    return Math.min(...os) <= S.sem ? 'partial' : 'unlearned'
  }
  function relation(gap) {
    if (Math.abs(gap) <= 0.8) return ['eq', '难度相当']
    return gap > 0 ? ['up', `偏难 +${gap.toFixed(1)}`] : ['down', `偏易 −${Math.abs(gap).toFixed(1)}`]
  }

  function model() {
    const papers = (S.sample === 3 ? P.papers : P.papers.slice(0, 1)).map(p => ({
      ...p, rows: p.rows.map(r => { const [pos, pts, type, diff, vols] = r.split('|'); return { pos, pts: +pts, type, diff: +diff, vols: vols.split(','), year: p.year } }),
    }))
    const years = papers.map(p => p.year).sort((a, b) => a - b)
    const newest = years[years.length - 1]
    const types = {}
    for (const p of papers) for (const r of p.rows) {
      const t = types[r.type] ??= { key: r.type, name: P.types[r.type][0], home: P.types[r.type][1], bank: P.types[r.type][2], other: P.types[r.type][3], occ: [] }
      t.occ.push(r)
    }
    for (const t of Object.values(types)) {
      t.years = [...new Set(t.occ.map(o => o.year))].sort()
      t.positions = [...new Set(t.occ.map(o => o.pos))].sort((a, b) => posKey(a) - posKey(b))
      t.weight = t.years.reduce((s, y) => s + 0.8 ** (newest - y), 0)
      t.total = t.occ.reduce((s, o) => s + o.pts, 0)
      t.avg = t.total / t.years.length
      t.diffs = t.occ.map(o => o.diff)
      t.state = stateOf([...new Set(t.occ.flatMap(o => o.vols))])
      t.tags = tagsOf(t, years.length, newest)
    }
    const ranked = Object.values(types).sort(years.length > 1
      ? (a, b) => b.years.length - a.years.length || b.weight - a.weight || b.avg - a.avg
      : (a, b) => b.total - a.total || posKey(a.positions[0]) - posKey(b.positions[0]))
    return { papers, years, newest, types, ranked, multi: years.length > 1 }
  }
  function tagsOf(t, n, newest) {
    const tags = []
    if (n > 1 && t.years.length === n) tags.push(['hot', `${n} 年都出现`])
    if (n > 1 && t.years.length > 1 && t.positions.length === 1) tags.push(['', '题位固定'])
    if (t.avg >= 10) tags.push(['hot', '高分值'])
    if (n > 1 && t.years.length === 1 && t.years[0] === newest) tags.push(['new', `${newest} 新出现`])
    if (n > 1 && !t.years.includes(newest)) tags.push(['gone', `${newest} 未出现`])
    if (n > 1 && t.occ.length > 1) {
      const sorted = [...t.occ].sort((a, b) => a.year - b.year)
      if (sorted[sorted.length - 1].diff - sorted[0].diff >= 0.8) tags.push(['', '难度上升'])
    }
    return tags
  }

  function renderHead(m) {
    $('scope').textContent = S.sem === 3 ? '学期范围：八年级上册（含七上、七下）· 已学、含后续内容、未学按题目涉及的册判断' : '学期范围：九年级下册（含全部六册）'
    $('sources').innerHTML = `<p>参加分析：${m.papers.map(p => esc(p.title) + (p.recall ? '·回忆版' : '')).join('、')}</p>
      <p>出现＝该题型在几套卷中出现，同卷多题计一次；题位按作答形式与题序对齐；同型题＝主题型相同的题，按题目记录计数；年份权重只用于同出现次数的排序。</p>`
    const last = m.papers[0].rows, by = { learned: [0, 0], partial: [0, 0], unlearned: [0, 0] }
    for (const r of last) { const s = stateOf(r.vols); by[s][0]++; by[s][1] += r.pts }
    const stable = m.ranked.filter(t => t.years.length === m.years.length)
    const stablePts = last.filter(r => stable.some(t => t.key === r.type)).reduce((s, r) => s + r.pts, 0)
    $('strip').innerHTML = `<span>参照 <b>${m.years.length}</b> 套：${m.years.join('、')}</span>
      <span>${m.newest} 卷：已学 <b>${by.learned[0]}</b> 题 ${by.learned[1]} 分 · 含后续内容 <b>${by.partial[0]}</b> 题 ${by.partial[1]} 分 · 未学 <b>${by.unlearned[0]}</b> 题 ${by.unlearned[1]} 分</span>
      ${m.multi ? `<span>${m.years.length} 年都出现的题型 <b>${stable.length}</b> 个，占 ${m.newest} 卷 ${stablePts} 分</span>` : ''}`
  }

  function renderRank(m) {
    $('rank-hint').textContent = m.multi
      ? '按出现年数排序；出现年数相同时，越近的年份越靠前，再按分值。点一行在右侧看题和同型题。'
      : '只有 1 套卷：按分值排序。再星标往年卷后，按出现年数排序并标出变化。'
    $('state-head').textContent = S.sem === 3 ? '八上' : '九下'
    const shown = m.ranked.filter(t => S.filter === 'all' || t.state === S.filter)
    const list = S.all ? shown : shown.slice(0, 10)
    $('rank').innerHTML = list.map(t => `<tr class="row ${t.key === S.type ? 'is-sel' : ''}" data-type="${t.key}" tabindex="0">
      <td><div>${esc(t.name)}</div>${t.tags.map(([c, x]) => `<span class="tag ${c}">${x}</span>`).join('')}</td>
      <td><span class="dots">${m.years.map(y => `<i class="${t.years.includes(y) ? 'on' : ''}" title="${y}"></i>`).join('')}</span> ${m.multi ? `${t.years.length}/${m.years.length} 年` : '本卷'}</td>
      <td>${t.positions.join('、')}</td>
      <td>${m.multi ? m.years.map(y => t.occ.filter(o => o.year === y).reduce((s, o) => s + o.pts, 0) || '—').join(' / ') : t.total + ' 分'}</td>
      <td>${Math.min(...t.diffs) === Math.max(...t.diffs) ? t.diffs[0].toFixed(1) : `${Math.min(...t.diffs).toFixed(1)}–${Math.max(...t.diffs).toFixed(1)}`}</td>
      <td><span class="st ${t.state}">${STATE_TEXT[t.state]}</span></td>
      <td>本校卷 ${t.bank} · 外地 ${t.other}</td></tr>`).join('')
    $('rank-more').textContent = S.all ? '收起' : `展开全部 ${shown.length} 个题型`
    $('rank-more').hidden = shown.length <= 10
  }

  function renderMap(m) {
    $('map-hint').textContent = m.multi ? '每年一列，按题位对齐；↔ 表示与前一年同题位同题型。点格子在右侧看题。' : '一套卷按卷面顺序排列；星标往年卷后自动增加年份列。'
    const cells = m.papers.flatMap(p => p.rows)
    $('map-filters').innerHTML = [['all', '全部'], ...['learned', 'partial', 'unlearned'].map(s => [s, `只看${STATE_TEXT[s]}`])]
      .map(([k, x]) => `<button type="button" data-filter="${k}" class="${S.filter === k ? 'on' : ''}">${x}</button>`).join('')
    $('map-head').innerHTML = `<tr><th>题位</th>${m.years.map(y => `<th>${y}</th>`).join('')}${m.multi ? '<th>最近变化</th>' : ''}</tr>`
    const at = (y, pos) => m.papers.find(p => p.year === y).rows.find(r => r.pos === pos)
    const positions = [...new Set(cells.map(r => r.pos))].sort((a, b) => posKey(a) - posKey(b))
    $('map').innerHTML = positions.map(pos => {
      const tds = m.years.map((y, i) => {
        const r = at(y, pos); if (!r) return '<td></td>'
        const s = stateOf(r.vols), prev = i > 0 && at(m.years[i - 1], pos)
        const cls = [s, r.type === S.type && (S.year === null || S.year === y) ? 'is-sel' : '', S.filter !== 'all' && S.filter !== s ? 'dim' : ''].join(' ')
        return `<td class="cell"><button type="button" class="cellbtn ${cls}" data-type="${r.type}" data-year="${y}">${prev && prev.type === r.type ? '<span class="same">↔ </span>' : ''}${esc(P.types[r.type][0])}<small>${r.pts} 分 · 难度 ${r.diff.toFixed(1)} · ${STATE_TEXT[s]}</small></button></td>`
      }).join('')
      let chg = ''
      if (m.multi) {
        const a = at(m.years[m.years.length - 2], pos), b = at(m.newest, pos)
        if (a && b) { const d = b.diff - a.diff; chg = a.type === b.type ? `题型不变${Math.abs(d) >= 0.8 ? ` · 难度 ${d > 0 ? '↑' : '↓'}${Math.abs(d).toFixed(1)}` : ''}` : '换题型' }
      }
      return `<tr><th>${pos}</th>${tds}${m.multi ? `<td class="chg">${chg}</td>` : ''}</tr>`
    }).join('')
  }

  function renderTrends(m) {
    const desc = [...m.papers]
    const struct = desc.map(p => `<tr><th>${p.year}</th>${['选', '填', '解'].map(f => { const rs = p.rows.filter(r => r.pos[0] === f); return `<td>${rs.length} 题 / ${rs.reduce((s, r) => s + r.pts, 0)} 分</td>` }).join('')}</tr>`).join('')
    const diff = desc.map(p => {
      const avg = p.rows.reduce((s, r) => s + r.diff, 0) / p.rows.length, hard = p.rows.filter(r => r.diff >= 7), top = [...p.rows].sort((a, b) => b.diff - a.diff)[0]
      return `<div>${p.year}：<span class="diffbar" style="width:${avg * 14}px"></span>平均 ${avg.toFixed(1)} · 难度不低于 7 的 ${hard.length} 题 · 最难 ${top.pos} ${top.diff.toFixed(1)}</div>`
    }).join('')
    const vols = desc.map(p => {
      const by = {}; for (const r of p.rows) by[P.types[r.type][1]] = (by[P.types[r.type][1]] || 0) + r.pts
      return `<div>${p.year}<div class="stack">${P.volumes.map(v => by[v.id] ? `<span style="width:${by[v.id]}%;background:${COLORS[v.id]}" title="${v.label} ${by[v.id]} 分"></span>` : '').join('')}</div></div>`
    }).join('') + `<div class="legend">${P.volumes.map(v => `<i style="background:${COLORS[v.id]}"></i>${v.label}`).join('')}</div>`
    const fresh = m.ranked.filter(t => t.years.length === 1 && t.years[0] === m.newest), gone = m.ranked.filter(t => !t.years.includes(m.newest))
    const change = m.multi
      ? `<p><b>${m.newest} 新出现</b>（${fresh.length}）：${fresh.map(t => esc(t.name)).join('、') || '无'}</p><p><b>${m.newest} 未出现</b>（${gone.length}）：${gone.map(t => esc(t.name)).join('、') || '无'}</p>`
      : '<p class="note">只有 1 套参照卷，无法比较。再星标 2 套年份已知的往年深圳中考卷，这里显示新出现与未出现的题型。</p>'
    $('trends').innerHTML = `<div><h3>卷面结构</h3><table><thead><tr><th>年份</th><th>选择</th><th>填空</th><th>解答</th></tr></thead><tbody>${struct}</tbody></table></div>
      <div><h3>难度</h3>${diff}</div><div><h3>各册分值（按题型所属册）</h3>${vols}</div><div><h3>题型变化</h3>${change}</div>`
  }

  function renderDetail(m) {
    const t = m.types[S.type]; if (!t) { $('detail').innerHTML = '<p class="meta">点左侧题型或格子查看。</p>'; return }
    const occ = [...t.occ].sort((a, b) => b.year - a.year), cur = occ.find(o => o.year === S.year) || occ[0]
    if (!(S.tab === 'bank' ? t.bank : t.other)) S.tab = S.tab === 'bank' ? 'other' : 'bank'
    const names = S.tab === 'bank' ? ['八上期末卷 A', '八上期中卷 B', '八上小测 3', '八上期末卷 D', '八上期中卷 E', '八上期末卷 F'] : ['2025 广州中考', '2024 杭州中考', '2025 成都中考', '2023 武汉中考', '2024 长沙中考', '2025 南京中考']
    const total = S.tab === 'bank' ? t.bank : t.other, offs = [-1.4, -0.5, 0.2, 0.6, 1.1, 1.9]
    const items = Array.from({ length: Math.min(total, 6) }, (_, i) => {
      const d = Math.max(1, Math.min(10, cur.diff + offs[i])), [c, x] = relation(d - cur.diff)
      return `<li><span>${names[i]} · 第 ${8 + i * 3} 题<br><small class="meta">难度 ${d.toFixed(1)}</small></span><span class="rel ${c}">${x}</span></li>`
    }).join('')
    $('detail').innerHTML = `<h2>${esc(t.name)}</h2><div>${t.tags.map(([c, x]) => `<span class="tag ${c}">${x}</span>`).join('')}</div>
      <div class="occ">${occ.map(o => `<button type="button" data-year="${o.year}" class="${o === cur ? 'on' : ''}">${o.year} ${o.pos}</button>`).join('')}</div>
      <div class="stem">示例题面：${cur.year} ${fullPos(cur.pos)}，${cur.pts} 分，难度 ${cur.diff.toFixed(1)}。正式版显示完整题面、配图和所有小问。</div>
      <button type="button" class="more" id="answer">答案与解析 ${S.answer ? '▲' : '▼'}</button>${S.answer ? '<div class="stem">示例解析（原地展开）</div>' : ''}
      <h3>考查内容</h3><div>${cur.vols.map(v => `<span class="st ${stateOf([v])}">${vlabel[v]}</span>`).join(' ')} <small class="meta">题型属于${vlabel[t.home]}</small></div>
      <h3>同型练习题</h3><div class="tabs"><button type="button" data-tab="bank" class="${S.tab === 'bank' ? 'on' : ''}">本校试卷 ${t.bank}</button><button type="button" data-tab="other" class="${S.tab === 'other' ? 'on' : ''}">外地中考 ${t.other}</button></div>
      <p class="meta">难度与 ${cur.year} ${cur.pos}（${cur.diff.toFixed(1)}）比较，相差不超过 0.8 记为相当。正式版每题可加入试卷篮。</p>
      ${total ? `<ul class="list">${items}</ul>${total > 6 ? `<p class="meta">共 ${total} 题，原型只列 6 题。</p>` : ''}` : '<p class="meta">题库里暂无同型题。</p>'}`
  }

  function render() {
    const m = model()
    if (!m.types[S.type]) { S.type = m.ranked[0].key; S.year = null }
    renderHead(m); renderRank(m); renderMap(m); renderTrends(m); renderDetail(m)
  }
  document.addEventListener('click', e => {
    const el = e.target.closest('[data-type],[data-filter],[data-tab],[data-year],#rank-more,#answer'); if (!el) return
    if (el.id === 'rank-more') S.all = !S.all
    else if (el.id === 'answer') S.answer = !S.answer
    else if (el.dataset.filter) S.filter = el.dataset.filter
    else if (el.dataset.tab) S.tab = el.dataset.tab
    else if (el.dataset.type) { S.type = el.dataset.type; S.year = el.dataset.year ? +el.dataset.year : null; S.answer = false }
    else if (el.dataset.year) S.year = +el.dataset.year
    render()
  })
  document.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.matches('tr.row')) e.target.click() })
  $('sample').addEventListener('change', e => { S.sample = +e.target.value; S.year = null; render() })
  $('semester').addEventListener('change', e => { S.sem = +e.target.value; render() })
  render()
})()
