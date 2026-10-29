// 三个版式共用的状态、规则与渲染管线。切版式只换渲染函数，状态不变。
window.App = (() => {
  const P = window.PROTO
  const tierRank = { weak: 0, unsteady: 1, stable: 2, insufficient: 3 }
  const tierText = { weak: '明显薄弱', unsteady: '还不稳', stable: '较稳定', insufficient: '证据不足' }
  const VARIANTS = {
    A: { label: '名单表 + 底部出卷条', render: null },
    B: { label: '左名单 · 右出卷单', render: null },
    C: { label: '学生 × 小节 矩阵', render: null },
  }
  const variantKeys = Object.keys(VARIANTS)

  const state = {
    variant: new URLSearchParams(location.search).get('variant') || 'A',
    selected: new Set(), anchor: null,
    search: '', classId: '', scoreMin: null, scoreMax: null, rangeError: '', scoreCustom: false,
    onlyWeak: false, sort: 'class',
    range: new Set(P.chapters.filter(c => c.learned).map(c => c.id)),
    expanded: new Set(), typeExpanded: new Set(), unlearnedOpen: false,
    purpose: 'training', mode: 'individual',
    rules: {
      training: { questionCount: 10, difficultyMax: 8, maxPerType: 1, maxWritten: 2, recent: 3 },
      handout: { questionCount: 30, difficultyMax: 8, maxPerType: 3, maxWritten: 8, recent: 3, newMax: 6, consolidate: 6 },
    },
    wrongBook: { exams: new Set(P.exams.map(e => e.id)), source: true, space: true },
    popover: null, drawer: null,
  }
  if (!VARIANTS[state.variant]) state.variant = 'A'

  const esc = s => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))
  const num = v => (Number.isFinite(v) ? v : '')
  const pct = v => v == null ? '无成绩' : `${Math.round(v * 100)}%`
  const learnedChapters = () => P.chapters.filter(c => c.learned)
  const learnedTypes = P.types.filter(t => t.learned)
  const studentById = id => P.students.find(s => s.id === id)
  const sectionById = id => { for (const c of P.chapters) for (const s of c.sections) if (s.id === id) return { ...s, chapter: c }; return null }
  const chapterById = id => P.chapters.find(c => c.id === id)
  const typeById = id => P.types.find(t => t.id === id)

  // ---- 名单筛选与排序 ----
  const weakCount = s => Object.values(s.tiers).filter(t => t === 'weak').length
  const unsteadyCount = s => Object.values(s.tiers).filter(t => t === 'unsteady').length
  function topWeakTypes(s, n = 2) {
    const weak = [], unst = []
    for (const t of learnedTypes) {
      const tier = s.tiers[t.id]
      if (tier === 'weak') weak.push(t)
      else if (tier === 'unsteady') unst.push(t)
    }
    const all = [...weak, ...unst]
    return { names: all.slice(0, n).map(t => t.name), extra: Math.max(0, all.length - n), weakOnly: weak }
  }
  function filtered() {
    const q = state.search.trim().toLowerCase()
    return P.students.filter(s => {
      if (state.classId && s.cls !== state.classId) return false
      if (q && !s.name.toLowerCase().includes(q) && !s.code.includes(q)) return false
      if (state.onlyWeak && weakCount(s) === 0) return false
      if (state.scoreMin != null || state.scoreMax != null) {
        if (s.score == null) return false
        if (state.scoreMin != null && s.score < state.scoreMin - 1e-9) return false
        if (state.scoreMax != null && s.score > state.scoreMax + 1e-9) return false
      }
      return true
    })
  }
  const byClass = (a, b) => a.cls.localeCompare(b.cls, 'zh-CN', { numeric: true })
    || a.code.localeCompare(b.code, 'zh-CN', { numeric: true })
  function visible() {
    const list = filtered()
    if (state.sort === 'scoreAsc') list.sort((a, b) => (a.score ?? 2) - (b.score ?? 2) || byClass(a, b))
    else if (state.sort === 'scoreDesc') list.sort((a, b) => (b.score ?? -1) - (a.score ?? -1) || byClass(a, b))
    else if (state.sort === 'weak') list.sort((a, b) => weakCount(b) - weakCount(a) || byClass(a, b))
    else list.sort(byClass)
    return list
  }
  function applyScoreRange(minStr, maxStr) {
    const lo = minStr.trim() === '' ? null : Number(minStr)
    const hi = maxStr.trim() === '' ? null : Number(maxStr)
    if ((lo != null && (Number.isNaN(lo) || lo < 0 || lo > 100)) || (hi != null && (Number.isNaN(hi) || hi < 0 || hi > 100))) {
      state.rangeError = '考试得分率必须在 0% 至 100% 之间。'; return
    }
    if (lo != null && hi != null && lo > hi) { state.rangeError = '得分率下限不能高于上限。'; return }
    state.rangeError = ''
    state.scoreMin = lo == null ? null : lo / 100
    state.scoreMax = hi == null ? null : hi / 100
  }
  function scoreLabel() {
    const lo = state.scoreMin == null ? null : Math.round(state.scoreMin * 100)
    const hi = state.scoreMax == null ? null : Math.round(state.scoreMax * 100)
    if (lo == null && hi == null) return '不限'
    if (lo === 0 && hi === 60) return '0–60%'
    if (lo === 60 && hi === 80) return '60–80%'
    if (lo === 80 && hi == null) return '80% 以上'
    return `${lo ?? 0}–${hi ?? 100}%`
  }
  function toggleStudent(id, shift) {
    const list = visible()
    if (shift && state.anchor != null) {
      const a = list.findIndex(s => s.id === state.anchor)
      const b = list.findIndex(s => s.id === id)
      if (a >= 0 && b >= 0) {
        const [lo, hi] = a < b ? [a, b] : [b, a]
        const target = !state.selected.has(id)
        for (let i = lo; i <= hi; i += 1) target ? state.selected.add(list[i].id) : state.selected.delete(list[i].id)
        return
      }
    }
    state.selected.has(id) ? state.selected.delete(id) : state.selected.add(id)
    state.anchor = id
  }
  function toggleFiltered() {
    const list = visible()
    if (list.length && list.every(s => state.selected.has(s.id))) list.forEach(s => state.selected.delete(s.id))
    else list.forEach(s => state.selected.add(s.id))
  }
  function toggleClassStudents(cls) {
    const inCls = visible().filter(s => s.cls === cls)
    if (inCls.length && inCls.every(s => state.selected.has(s.id))) inCls.forEach(s => state.selected.delete(s.id))
    else inCls.forEach(s => state.selected.add(s.id))
  }
  function exampleSelect() {
    if (state.selected.size) { state.selected.clear(); return }
    P.students.filter(s => s.cls === '9班' && s.score != null).sort((a, b) => a.score - b.score)
      .slice(0, 12).forEach(s => state.selected.add(s.id))
  }

  // ---- 训练范围 ----
  function chapterChecked(ch) {
    if (state.range.has(ch.id)) return 'yes'
    const secs = ch.sections.map(s => s.id)
    const n = secs.filter(id => state.range.has(id)).length
    if (secs.length && n === secs.length) return 'yes'
    return n ? 'partial' : 'no'
  }
  function toggleChapter(ch) {
    if (chapterChecked(ch) !== 'no') {
      state.range.delete(ch.id); ch.sections.forEach(s => state.range.delete(s.id))
    } else {
      ch.sections.forEach(s => state.range.delete(s.id)); state.range.add(ch.id)
    }
  }
  function toggleSection(sec, chapter) {
    if (state.range.has(sec.id)) { state.range.delete(sec.id); return }
    if (state.range.has(chapter.id)) {
      // 章勾选时点小节：章展开为其余小节，此节移出范围
      state.range.delete(chapter.id)
      chapter.sections.forEach(s => { if (s.id !== sec.id) state.range.add(s.id) })
      return
    }
    state.range.add(sec.id)
  }
  function selectLearned() {
    P.chapters.forEach(c => { if (c.learned) { c.sections.forEach(s => state.range.delete(s.id)); state.range.add(c.id) } })
  }
  function rangeSections() {
    const out = new Set()
    for (const c of P.chapters) {
      if (state.range.has(c.id)) c.sections.forEach(s => out.add(s.id))
      else c.sections.forEach(s => { if (state.range.has(s.id)) out.add(s.id) })
    }
    return out
  }
  function rangeLabel() {
    if (!state.range.size) return '未选范围'
    const learned = learnedChapters()
    if (learned.every(c => state.range.has(c.id)) && learned.every(c => !c.sections.some(s => state.range.has(s.id)))
      && state.range.size === learned.length) return `已学 ${learned.length} 章`
    const nCh = P.chapters.filter(c => state.range.has(c.id)).length
    const nSec = [...state.range].filter(id => sectionById(id)).length
    return `${nCh} 章 ${nSec} 节`
  }
  function rangeSummaryText() {
    if (!state.range.size) return '未选训练范围'
    const parts = []
    for (const c of P.chapters) {
      const chs = chapterChecked(c)
      if (chs === 'no') continue
      const short = c.label.split(' ')[0]
      if (chs === 'yes') parts.push(short)
      else {
        const n = c.sections.filter(s => state.range.has(s.id)).length
        parts.push(`${short}·${n} 节`)
      }
    }
    return `${parts.join('、')} · 共 ${rangeSections().size} 节`
  }

  // ---- 统计（已选学生优先，否则按筛出名单）----
  function statsStudents() { return state.selected.size ? [...state.selected].map(studentById) : filtered() }
  function basisText() {
    return state.selected.size
      ? `按已选 ${state.selected.size} 人统计，每人取本节最弱档位`
      : `未勾选学生，暂按筛出 ${filtered().length} 人统计`
  }
  function tierForTypes(s, typeIds) {
    let best = null
    for (const id of typeIds) {
      const t = s.tiers[id]
      if (t && (best == null || tierRank[t] < tierRank[best])) best = t
    }
    return best
  }
  const sectionTier = (s, sec) => tierForTypes(s, sec.typeIds || [])
  function statsFor(students, typeIds) {
    const c = { weak: 0, unsteady: 0, stable: 0, insufficient: 0 }
    for (const s of students) { const t = tierForTypes(s, typeIds); if (t) c[t] += 1 }
    c.total = c.weak + c.unsteady + c.stable + c.insufficient
    return c
  }
  const sectionStats = (students, sec) => statsFor(students, sec.typeIds || [])
  const chapterStats = (students, ch) => statsFor(students, ch.sections.flatMap(s => s.typeIds || []))
  function typeStats(students, t) {
    let weak = 0, unsteady = 0
    for (const s of students) { const v = s.tiers[t.id]; if (v === 'weak') weak += 1; else if (v === 'unsteady') unsteady += 1 }
    return { weak, unsteady }
  }
  const examWrong = (examId, students) => students.reduce((n, s) => n + (s.examWrong[examId] || 0), 0)

  // ---- 出卷校验与文案 ----
  const purposeNote = () => state.purpose === 'training'
    ? '回收批改，更新掌握度。批改调用模型、产生费用，批改前另行确认。'
    : state.purpose === 'handout'
      ? '只打印，答案解析在末尾；不回收、不更新掌握度。'
      : '汇集所选考试的错题，每人一份 Word，答案解析在末尾。'
  const paperLabel = () => state.purpose === 'handout' ? '讲义' : '训练卷'
  const countLabel = () => state.purpose === 'handout' && state.mode === 'individual' ? '每人题数上限' : '每卷题数'
  const countCap = () => state.purpose === 'training' ? '8–12 题' : '至少 1 题'
  const ruleNote = () => state.purpose === 'handout' ? '只排除考试原题，可复用历史训练题；0 = 不排除。' : '排除近期考试与训练原题；0 = 不排除。'
  function rulesValid() {
    if (state.purpose === 'wrong_book') return true
    const r = state.rules[state.purpose]
    const int = Number.isInteger
    const q = r.questionCount
    if (state.purpose === 'training' ? !(int(q) && q >= 8 && q <= 12) : !(int(q) && q >= 1)) return false
    if (!int(r.difficultyMax) || r.difficultyMax < 1 || r.difficultyMax > 10) return false
    if (!int(r.maxPerType) || r.maxPerType < 1 || r.maxPerType > q) return false
    if (!int(r.maxWritten) || r.maxWritten < 0 || r.maxWritten > q) return false
    if (!int(r.recent) || r.recent < 0) return false
    if (state.purpose === 'handout' && state.mode === 'individual') {
      if (!int(r.newMax) || r.newMax < 0 || r.newMax > q) return false
      if (!int(r.consolidate) || r.consolidate < 0 || r.consolidate > q) return false
    }
    return true
  }
  function blockedReason() {
    if (!state.selected.size) return '请先勾选学生'
    if (state.purpose === 'wrong_book') return state.wrongBook.exams.size ? null : '请选择考试'
    if (!state.range.size) return '请勾选训练范围'
    return rulesValid() ? null : '请检查题数与各项上限'
  }
  function summaryText() {
    const n = state.selected.size
    if (state.purpose === 'wrong_book') return `${n} 名学生 · 各 1 份错题本 Word · 已选 ${state.wrongBook.exams.size} 场考试`
    const r = state.rules[state.purpose]
    return state.mode === 'individual'
      ? `${n} 名学生 · 各 1 份${paperLabel()} · 每份 ≤${r.questionCount} 题 · 难度 ≤${r.difficultyMax} 级`
      : `${n} 名学生共用 1 份${paperLabel()} · ≤${r.questionCount} 题 · 难度 ≤${r.difficultyMax} 级`
  }
  function primaryLabel() {
    if (state.purpose === 'wrong_book') return state.selected.size === 1 ? '导出错题本（Word）' : `导出错题本（${state.selected.size} 份 Word · ZIP）`
    return `生成${paperLabel()}草稿 →`
  }

  // ---- 共用 HTML 片段 ----
  const typeInfo = {}
  for (const t of P.types) { const s = sectionById(t.sectionId); typeInfo[t.id] = { name: t.name, code: s.code, label: s.label } }
  const h = {
    seg(field, options, cls = '') {
      return `<div class="seg ${cls}" role="group">${options.map(([v, l]) =>
        `<button type="button" data-action="seg" data-field="${field}" data-val="${v}" class="${state[field] === v ? 'is-active' : ''}">${l}</button>`).join('')}</div>`
    },
    scorePill(s) {
      const cls = s.score == null ? 'none' : s.score >= 0.8 ? 'hi' : s.score >= 0.6 ? 'mid' : 'lo'
      return `<span class="score-pill ${cls}">${pct(s.score)}</span>`
    },
    tierBar(st) {
      const total = st.total || 1
      return `<span class="tierbar">${['weak', 'unsteady', 'stable', 'insufficient'].map(k =>
        st[k] ? `<i class="${k}" style="flex-grow:${st[k] / total * 100}"></i>` : '').join('')}</span>`
    },
    legend() {
      return `<span class="legend">${[['weak', '明显薄弱'], ['unsteady', '还不稳'], ['stable', '稳定'], ['insufficient', '证据不足'], ['none', '无作答']]
        .map(([k, l]) => `<span class="lg"><i class="tierbox ${k}"></i>${l}</span>`).join('')}</span>`
    },
    pop(id, btnHtml, popHtml, cls = '') {
      return `<span class="pop-anchor">${btnHtml.replace('%POP%', id)}${state.popover === id ? `<div class="popover ${cls}">${popHtml}</div>` : ''}</span>`
    },
    scorePopHtml() {
      const presets = [['', '60', '0–60%'], ['60', '80', '60–80%'], ['80', '', '80% 以上'], ['', '', '不限']]
      const lo = state.scoreMin == null ? '' : String(Math.round(state.scoreMin * 100))
      const hi = state.scoreMax == null ? '' : String(Math.round(state.scoreMax * 100))
      const on = (a, b) => lo === a && hi === b ? ' is-on' : ''
      return `<div class="pop-title">考试得分率</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">${presets.map(([a, b, l]) =>
          `<button type="button" class="chip${on(a, b)}" data-action="score-preset" data-min="${a}" data-max="${b}">${l}</button>`).join('')}</div>
        <div style="display:flex;align-items:center;gap:6px;font-size:13px">
          <input class="inp inp-num" style="width:56px" data-role="smin" value="${lo}" placeholder="不限" data-focus-id="smin">% 至
          <input class="inp inp-num" style="width:56px" data-role="smax" value="${hi}" placeholder="不限" data-focus-id="smax">%
          <button type="button" class="btn" data-action="score-apply">应用</button></div>
        ${state.rangeError ? `<p class="warn-text" style="font-size:12px;margin:8px 0 0">${state.rangeError}</p>` : ''}`
    },
    ruleRows() {
      const r = state.rules[state.purpose]
      const row = (label, field, unit) => `<label>${label}<input class="inp inp-num" type="number" data-change="rule" data-field="${field}" value="${num(r[field])}" data-focus-id="rule-${field}">${unit}</label>`
      const rows = [row('同一题型最多', 'maxPerType', '道')]
      if (state.purpose === 'handout' && state.mode === 'individual') {
        rows.push(row('新练习最多', 'newMax', '道'), row('巩固题最多', 'consolidate', '道'))
      }
      rows.push(row('解答题最多', 'maxWritten', '道'), row('近期原题排除次数', 'recent', '次'))
      return `<div class="rf">${rows.join('')}</div><p>${ruleNote()}</p>`
    },
    wrongBookBlock() {
      const sel = [...state.selected].map(studentById)
      return `<div class="exam-list">${P.exams.map(e =>
        `<label class="ck"><input type="checkbox" data-change="wb-exam" data-id="${e.id}" ${state.wrongBook.exams.has(e.id) ? 'checked' : ''}>${e.name}<small>已选学生错题 ${examWrong(e.id, sel)} 道</small></label>`).join('')}</div>
        <label class="ck"><input type="checkbox" data-change="wb-opt" data-field="source" ${state.wrongBook.source ? 'checked' : ''}>每题标注来源（考试 · 题号）</label>
        <label class="ck"><input type="checkbox" data-change="wb-opt" data-field="space" ${state.wrongBook.space ? 'checked' : ''}>每题后留作答空白</label>`
    },
    blockedCaption() {
      const b = blockedReason()
      return b ? `<span class="warn-text">${b}</span>` : `<span class="cap">${summaryText()}</span>`
    },
    primary(cls = '') {
      return `<button type="button" class="btn-primary ${cls}" ${blockedReason() ? 'disabled' : ''} data-action="go">${primaryLabel()}</button>`
    },
    drawerHtml() {
      if (!state.drawer) return ''
      const s = studentById(state.drawer)
      const pts = learnedTypes.filter(t => ['weak', 'unsteady'].includes(s.tiers[t.id]))
        .sort((a, b) => tierRank[s.tiers[a.id]] - tierRank[s.tiers[b.id]]).slice(0, 10)
      return `<div class="overlay" data-action="drawer-close"></div><aside class="drawer" role="dialog">
        <h2>${esc(s.name)}</h2>
        <p class="dmeta">${s.code} · ${s.cls}</p>
        <p class="dmeta">本学期考试得分率 <strong>${pct(s.score)}</strong></p>
        <h3>明显薄弱与还不稳</h3>
        <ul>${pts.length ? pts.map(t => { const i = typeInfo[t.id]; const tier = s.tiers[t.id]
          return `<li><span>${i.code} ${i.label} · ${esc(i.name)}</span><small>${tierText[tier]}</small></li>` }).join('')
          : '<li><span class="muted">暂无明显薄弱或还不稳的条目。</span></li>'}</ul>
        <div class="dfoot"><button type="button" class="btn-primary" data-action="drawer-wb">只给此人出错题本</button>
        <a href="javascript:void 0" data-action="evidence">查看作答证据 →</a></div></aside>`
    },
    pillHtml() {
      const v = state.variant
      return `<div class="pill">
        <button type="button" data-action="prev-variant" aria-label="上一版式">◀</button>
        <span class="pill-label">原型 · ${v} ${VARIANTS[v].label}</span>
        <button type="button" data-action="next-variant" aria-label="下一版式">▶</button>
        <button type="button" class="pill-demo" data-action="example">${state.selected.size ? '清空勾选' : '示例勾选'}</button></div>`
    },
  }

  // ---- 渲染管线：保留滚动位置与焦点 ----
  let toastTimer = null
  function toast(msg) {
    let el = document.getElementById('proto-toast')
    if (!el) { el = document.createElement('div'); el.id = 'proto-toast'; el.className = 'toast'; document.body.appendChild(el) }
    el.textContent = msg
    clearTimeout(toastTimer)
    toastTimer = setTimeout(() => el.remove(), 2200)
  }
  function setVariant(v) {
    if (!VARIANTS[v] || v === state.variant) return
    state.variant = v
    state.popover = null
    history.replaceState(null, '', `?variant=${v}`)
    render()
  }
  function render() {
    const scrolls = {}
    document.querySelectorAll('[data-scroll-key]').forEach(el => { scrolls[el.dataset.scrollKey] = { t: el.scrollTop, l: el.scrollLeft } })
    const ae = document.activeElement
    const focus = ae && ae.dataset && ae.dataset.focusId ? { id: ae.dataset.focusId, s: ae.selectionStart, e: ae.selectionEnd } : null
    document.getElementById('root').innerHTML = VARIANTS[state.variant].render()
    document.querySelectorAll('input[data-ind]').forEach(el => { el.indeterminate = true })
    renderChrome()
    document.querySelectorAll('[data-scroll-key]').forEach(el => {
      const p = scrolls[el.dataset.scrollKey]
      if (p) { el.scrollTop = p.t; el.scrollLeft = p.l }
    })
    if (focus) {
      const el = document.querySelector(`[data-focus-id="${focus.id}"]`)
      if (el) { el.focus(); try { el.setSelectionRange(focus.s, focus.e) } catch (_) { /* number 输入不支持选区 */ } }
    }
  }
  function renderChrome() {
    document.getElementById('pageMeta').innerHTML =
      `八年级上册 · 本学期 ${P.exams.length} 场考试 + 已发布训练 · ${P.students.length} 名学生 ` +
      h.pop('meta', `<button type="button" class="icon-btn" data-action="pop" data-pop="%POP%" aria-label="口径说明" title="口径说明">ⓘ</button>`,
        `<div class="pop-title">口径说明</div><p class="note" style="max-width:300px">范围：八年级上册。证据：本学期 ${P.exams.length} 场考试与已发布训练的作答结果。得分率为本学期考试加权得分率；“明显薄弱／还不稳／稳定／证据不足”按各题型最新证据定档，无作答证据的小节显示虚线空框。人数为全年级 ${P.students.length} 名学生。</p>`,
        'right')
    document.getElementById('chrome').innerHTML = h.pillHtml()
    document.getElementById('overlay-root').innerHTML = h.drawerHtml()
  }

  // ---- 事件 ----
  const actions = {
    pop: el => { const id = el.dataset.pop; state.popover = state.popover === id ? null : id },
    seg: el => { state[el.dataset.field] = el.dataset.val },
    'toggle-student': (el, ev) => toggleStudent(el.dataset.id, ev.shiftKey),
    'toggle-filtered': () => toggleFiltered(),
    'clear-selected': () => { state.selected.clear(); state.anchor = null },
    'group-toggle': el => toggleClassStudents(el.dataset.cls),
    'score-preset': el => applyScoreRange(el.dataset.min, el.dataset.max),
    'score-apply': el => {
      const p = el.closest('.popover, .vb-f2')
      applyScoreRange(p.querySelector('[data-role=smin]').value, p.querySelector('[data-role=smax]').value)
    },
    'score-custom': () => { state.scoreCustom = !state.scoreCustom },
    'sort-head': el => {
      const v = el.dataset.val
      if (v === 'score') state.sort = state.sort === 'scoreAsc' ? 'scoreDesc' : 'scoreAsc'
      else state.sort = v
    },
    ch: el => toggleChapter(chapterById(el.dataset.id)),
    sec: el => { const s = sectionById(el.dataset.id); toggleSection(s, s.chapter) },
    'range-learned': () => selectLearned(),
    'range-clear': () => state.range.clear(),
    expand: el => { const id = el.dataset.id; state.expanded.has(id) ? state.expanded.delete(id) : state.expanded.add(id) },
    'type-expand': el => { const id = el.dataset.id; state.typeExpanded.has(id) ? state.typeExpanded.delete(id) : state.typeExpanded.add(id) },
    unlearned: () => { state.unlearnedOpen = !state.unlearnedOpen },
    'sec-weak-pick': el => {
      const sec = sectionById(el.dataset.id)
      const adds = filtered().filter(s => sectionTier(s, sec) === 'weak')
      adds.forEach(s => state.selected.add(s.id))
      toast(`已勾选 ${sec.code} 明显薄弱的 ${adds.length} 人`)
    },
    'chip-x': el => state.selected.delete(el.dataset.id),
    'names-expand': () => { state.namesExpanded = !state.namesExpanded },
    drawer: el => { state.drawer = el.dataset.id },
    'drawer-close': () => { state.drawer = null },
    'drawer-wb': () => { state.selected = new Set([state.drawer]); state.purpose = 'wrong_book'; state.drawer = null },
    evidence: () => toast('原型：此处打开作答证据页，不跳转'),
    go: () => toast('原型：此处进入草稿页，不生成真实草稿'),
    'prev-variant': () => setVariant(variantKeys[(variantKeys.indexOf(state.variant) + variantKeys.length - 1) % variantKeys.length]),
    'next-variant': () => setVariant(variantKeys[(variantKeys.indexOf(state.variant) + 1) % variantKeys.length]),
    example: () => exampleSelect(),
  }
  const changes = {
    'only-weak': el => { state.onlyWeak = el.checked },
    'sort-sel': el => { state.sort = el.value },
    rule: el => { state.rules[state.purpose][el.dataset.field] = el.value === '' ? NaN : Number(el.value) },
    'wb-exam': el => { el.checked ? state.wrongBook.exams.add(el.dataset.id) : state.wrongBook.exams.delete(el.dataset.id) },
    'wb-opt': el => { state.wrongBook[el.dataset.field] = el.checked },
  }
  function boot() {
    const railIcons = [
      'M3 10.5 12 3l9 7.5M5 9.5V21h14V9.5', 'M7 3h8l4 4v14H7zM15 3v4h4', 'M4 19V5m0 14h16M8 15v-4m4 4V8m4 7v-2',
      'M5 19l1-4L16 5l3 3L9 18zM14 7l3 3', 'M8 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6Zm8 10v-2a5 5 0 0 0-10 0v2m14-4v-2a4 4 0 0 0-3-3.9',
      'M4 5h16v11H4zM8 21h8m-4-5v5', 'M6 3h12v18l-3-2-3 2-3-2-3 2zM9 8h6M9 12h6', 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8Zm0-5v2m0 14v2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M3 12h2m14 0h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4',
      'M12 6a9 9 0 1 0 9 9M12 6v6l4 2',
    ]
    document.getElementById('railItems').innerHTML = railIcons.map((d, i) =>
      `<button type="button" class="rail-item${i === 3 ? ' is-active' : ''}" tabindex="-1"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="${d}"/></svg></button>`).join('')
    document.addEventListener('click', ev => {
      const el = ev.target.closest('[data-action]')
      if (el) { actions[el.dataset.action]?.(el, ev); render(); return }
      if (!ev.target.closest('.pop-anchor') && !ev.target.closest('.drawer') && state.popover) { state.popover = null; render() }
    })
    document.addEventListener('input', ev => {
      const el = ev.target.closest('[data-input]')
      if (el && el.dataset.input === 'search') { state.search = el.value; render() }
    })
    document.addEventListener('change', ev => {
      const el = ev.target.closest('[data-change]')
      if (el) { changes[el.dataset.change]?.(el); render() }
    })
    document.addEventListener('keydown', ev => {
      if (ev.key === 'Escape') {
        if (state.drawer) { state.drawer = null; render() }
        else if (state.popover) { state.popover = null; render() }
        return
      }
      const tag = (document.activeElement || {}).tagName
      if (/^(INPUT|SELECT|TEXTAREA)$/.test(tag)) return
      if (ev.key === 'ArrowLeft') actions['prev-variant']()
      else if (ev.key === 'ArrowRight') actions['next-variant']()
    })
    render()
  }

  return {
    state, VARIANTS, tierText, esc, pct, num, byClass, paperLabel,
    filtered, visible, weakCount, unsteadyCount, topWeakTypes,
    sectionTier, sectionStats, chapterStats, typeStats, statsStudents, basisText,
    chapterChecked, rangeSections, rangeLabel, rangeSummaryText,
    examWrong, purposeNote, countLabel, countCap, blockedReason, summaryText, primaryLabel, scoreLabel,
    toast, render, boot, h,
  }
})()
