const VIEW = (() => {
  const { tiers, countsFor, chapters } = DEMO
  const tierKeys = Object.keys(tiers)
  const statusOf = { taken: '实考', absent: '缺考', missing: '无成绩' }
  const standingTone = { 培优: 'top', 中上: 'upper', 中下: 'lower', 辅导: 'support' }
  const icon = name => `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`
  const pct = value => `${Math.round(value)}%`
  const chapterOf = item => chapters[item.chapter - 1]
  const byMastery = (a, b) => a.mastery - b.mastery
  const statusTag = tier => `<span class="status-tag tone-${tier}">${tiers[tier]}</span>`

  function action(label, name, focus, value = '', arrow = '') {
    return `<button type="button" class="text-button" data-action="${name}" data-focus="${focus}" data-value="${value}">${label}${arrow ? icon(arrow) : ''}</button>`
  }

  function chapterRows(items) {
    return chapters.map(chapter => {
      const observed = items.filter(item => item.chapter === chapter.id)
      const counts = countsFor(observed)
      return { ...chapter, observed: observed.length, counts, concern: counts.weak + counts.unsteady }
    })
  }

  function attention(student, variant) {
    const observed = student.items.length
    if (!observed) return '<span class="attention-line muted">暂无题型作答</span>'
    const counts = countsFor(student.items)
    const concern = counts.weak + counts.unsteady
    const keys = concern ? ['weak', 'unsteady'] : ['stable', 'insufficient']
    const signals = keys.filter(key => counts[key]).map(key =>
      `<span class="tone-${key}">${tiers[key]}<b>${counts[key]}</b></span>`).join('')
    const max = variant === 'B' && concern ? chapterRows(student.items).sort((a, b) => b.concern - a.concern)[0] : null
    const hint = max ? `${max.name}最多 · ${max.concern} 项` : `有作答 ${observed} 项`
    return `<div class="attention-line">${signals}</div><div class="attention-sub">${hint}</div>`
  }

  function trend(standing) {
    if (!standing) return ''
    const { trend: change, swing } = standing
    let changeLabel = ''
    if (Math.abs(change) >= 15) {
      const points = Math.round(change)
      const tone = points > 0 ? 'stable' : 'weak'
      const label = points > 0 ? `↑ +${points}` : `↓ ${points}`
      const detail = points > 0 ? `上升 ${points} 个百分点` : `下滑 ${-points} 个百分点`
      changeLabel = `<span class="tone-${tone}" title="最近一场相对此前实考平均位次百分位${detail}" aria-label="${detail}">${label}</span>`
    }
    const swingLabel = swing >= 30 ? `<span class="trend-swing" title="最好与最差一场相差 ${Math.round(swing)} 个百分点">波动大</span>` : ''
    return `<span class="trend-line">${changeLabel}${swingLabel}</span>`
  }

  function points(attempts, width, top, bottom) {
    return attempts.map((exam, index) => ({
      ...exam,
      x: (index + 0.5) / attempts.length * width,
      y: exam.status === 'taken' ? bottom - exam.percentile / 100 * (bottom - top) : null,
    }))
  }

  function segments(pts, className = '') {
    return pts.slice(1).map((point, index) => {
      const before = pts[index]
      return before.y === null || point.y === null ? ''
        : `<line class="${className}" x1="${before.x}" y1="${before.y}" x2="${point.x}" y2="${point.y}"/>`
    }).join('')
  }

  function sparkline(attempts) {
    const width = attempts.length * 26
    const pts = points(attempts, width, 5, 27)
    const label = pts.map(point => `${point.name}${point.y === null ? statusOf[point.status] : pct(point.percentile)}`).join('，')
    const marks = pts.map(point => {
      if (point.y !== null) return `<circle cx="${point.x}" cy="${point.y}" r="2.8"/>`
      if (point.status === 'absent') return `<circle class="absent-mark" cx="${point.x}" cy="12" r="3.2"/><text x="${point.x}" y="27" fill="var(--weak)">缺</text>`
      return `<text x="${point.x}" y="20" fill="var(--muted)">—</text>`
    }).join('')
    return `<svg class="spark" viewBox="0 0 ${width} 32" role="img" aria-label="${label}"><title>${label}</title>${segments(pts)}${marks}</svg>`
  }

  function attendance(attempts) {
    const taken = attempts.filter(exam => exam.status === 'taken').length
    const absent = attempts.filter(exam => exam.status === 'absent').length
    const missing = attempts.length - taken - absent
    return `<div class="attendance"><span>实考 <b>${taken} / ${attempts.length} 场</b></span>
      ${absent ? `<span class="tone-weak">缺考 <b>${absent}</b> 场</span>` : ''}
      ${missing ? `<span>无成绩 <b>${missing}</b> 场</span>` : ''}</div>`
  }

  function examSummary(student, attempts, chosen, chartId) {
    const current = attempts.find(exam => exam.id === chosen) ?? attempts.at(-1)
    const width = 600
    const pts = points(attempts, width, 6, 110)
    const windowWidth = width / attempts.length
    const highlightX = pts.find(point => point.id === current.id).x
    const marks = pts.filter(point => point.y !== null).map(point => {
      const halo = point.id === current.id ? `<circle class="selected-halo" cx="${point.x}" cy="${point.y}" r="7"/>` : ''
      return `${halo}<circle class="spot" cx="${point.x}" cy="${point.y}" r="4"/>`
    }).join('')
    const graph = attempts.some(exam => exam.status === 'taken') ? `<div class="exam-plot" aria-hidden="true">
      <div class="y-axis"><span>100%</span><span>50%</span><span>0%</span></div>
      <svg class="plot" viewBox="0 0 600 116" preserveAspectRatio="none">
        <rect x="${highlightX - windowWidth / 2}" y="6" width="${windowWidth}" height="104" fill="var(--selected)"/>
        <path class="guide" d="M0 6h600 M0 110h600" fill="none"/>
        <line class="guide middle" x1="0" x2="600" y1="58" y2="58"/>
        ${segments(pts, 'series')}${marks}
      </svg></div>` : ''
    const buttons = attempts.map(exam => {
      const label = exam.status === 'taken' ? pct(exam.percentile) : statusOf[exam.status]
      const tone = exam.status === 'absent' ? 'tone-weak' : ''
      return `<button type="button" class="exam-tick" data-action="exam" data-value="${exam.id}" data-chart="${chartId}" data-student="${student.id}"
        data-focus="exam-${chartId}-${student.id}-${exam.id}" aria-pressed="${exam.id === current.id}">
        <span>${exam.name}</span><b class="${tone}">${label}</b></button>`
    }).join('')
    const facts = current.status === 'taken' ? `<span>得分 ${current.score} / ${current.full}</span><span>同场第 ${current.rank} / ${current.participants} 名</span>`
      : `<span class="${current.status === 'absent' ? 'tone-weak' : ''}">${statusOf[current.status]}</span>`
    return `<div class="exam-figure" style="--exam-count:${attempts.length}">${graph}<div class="exam-axis" aria-label="选择场次">${buttons}</div>
      <div class="exam-readout" aria-live="polite"><b>${current.name}</b>${facts}</div></div>`
  }

  function meter(counts, total) {
    return `<div class="meter" aria-hidden="true">${tierKeys.filter(key => counts[key]).map(key =>
      `<span class="fill-${key}" style="width:${counts[key] * 100 / total}%"></span>`).join('')}</div>`
  }

  function distribution(student) {
    const counts = countsFor(student.items)
    const legend = tierKeys.filter(key => counts[key]).map(key =>
      `<span><i class="fill-${key}" aria-hidden="true"></i>${tiers[key]} <b>${counts[key]}</b></span>`).join('')
    return `<div class="distribution">${meter(counts, student.items.length)}<div class="distribution-key">${legend}</div></div>`
  }

  function targetList(items, showChapter, context) {
    return `<ul class="priority-list">${items.map(item => `<li>
      <button type="button" class="priority-item" title="${item.title} · 查看作答证据" data-action="target" data-value="${item.id}" data-focus="target-${context}-${item.id}">
        <span class="priority-identity"><span class="priority-name">${item.title}</span>${showChapter ? `<small>${chapterOf(item).name} · 作答 ${item.observations} 处</small>` : ''}</span>
        ${statusTag(item.tier)}<span class="priority-mastery" title="掌握度" aria-label="掌握度 ${pct(item.mastery)}">${pct(item.mastery)}</span>
      </button></li>`).join('')}</ul>`
  }

  function priority(student, context) {
    const counts = countsFor(student.items)
    const items = ['weak', 'unsteady'].flatMap(tier => student.items.filter(item => item.tier === tier).sort(byMastery)).slice(0, 3)
    const browse = context === 'pane' ? action('全部题型', 'pane-tab', 'pane-all-types', 'types', 'arrow')
      : action('全部题型', 'targets', `${context}-targets`, '', 'arrow')
    if (items.length) return `<div class="priority-head"><h4>需关注题型 · 先看 ${items.length} 项</h4>
      ${browse}</div>${targetList(items, true, context)}`
    const heading = counts.stable ? '<p class="steady-summary">当前有作答的题型中，<b>未检出需关注项</b>。</p>'
      : '<p class="steady-summary">当前题型均为<b>证据不足</b>，需要更多作答才能判断。</p>'
    return `<div class="priority-head">${heading}${browse}</div>`
  }

  function inline(student, attempts, chosen) {
    const observed = student.items.length
    return `<div class="inline-detail ${observed ? '' : 'exam-only'}" id="selected-detail">
      <section aria-label="各场位置">
        <div class="detail-title"><h3>各场位置</h3><span class="detail-scope">位次百分位 · 同场全部参考者</span></div>
        ${attendance(attempts)}
        ${observed ? '' : '<p class="empty-note">本册暂无题型作答。</p>'}
        ${examSummary(student, attempts, chosen, 'row')}
      </section>
      ${observed ? `<section aria-label="本册题型">
        <div class="detail-title"><h3>本册题型</h3><span class="detail-scope">有作答 ${observed} 项</span>
          ${action('看卡点链路', 'stuck', 'inline-stuck', student.id)}</div>${distribution(student)}${priority(student, 'row')}
      </section>` : ''}
    </div>`
  }

  function chapterDetail(student, attempts) {
    const observed = student.items.length
    const section = observed ? `<table class="chapter-matrix" aria-label="各章题型档位分布">
      <colgroup><col><col><col><col><col><col><col></colgroup>
      <thead><tr><th scope="col">章节</th><th scope="col">有作答</th><th scope="col">档位占比</th>
        ${tierKeys.map(key => `<th scope="col">${tiers[key]}</th>`).join('')}</tr></thead>
      <tbody>${chapterRows(student.items).map(chapter => `<tr>
        <td>${action(`<span class="chapter-index">${chapter.label}</span> ${chapter.name}`, 'chapter', `matrix-${chapter.id}`, chapter.id, 'right')}</td>
        <td>${chapter.observed || '<span class="muted">—</span>'}</td>
        <td>${chapter.observed ? meter(chapter.counts, chapter.observed) : '<span class="muted">无作答</span>'}</td>
        ${tierKeys.map(key => `<td class="tone-${key}">${chapter.counts[key] || '<span aria-label="0 项"></span>'}</td>`).join('')}
      </tr>`).join('')}</tbody></table><p class="chapter-foot">各章占比以该章有作答的题型数为分母。</p>`
      : `<p class="empty-note">本册暂无题型作答。</p>${attendance(attempts)}`
    return `<div class="chapter-detail" id="selected-detail"><div class="chapter-title">
      <h3>章节分布</h3>${observed ? `<p>有作答 ${observed} 项</p>` : '<p></p>'}
      <div class="chapter-actions">${action('看各场位置', 'exam-dialog', 'matrix-exam')}
        ${observed ? action('全部题型', 'targets', 'matrix-targets', '', 'arrow') : ''}</div></div>
      ${section}</div>`
  }

  function targetBrowser(items, filter, context) {
    const counts = countsFor(items)
    const allowed = {
      focus: ['weak', 'unsteady'], stable: ['stable'], insufficient: ['insufficient'], all: tierKeys,
    }
    const options = [
      ['focus', '需关注', counts.weak + counts.unsteady], ['stable', '较稳定', counts.stable],
      ['insufficient', '证据不足', counts.insufficient], ['all', '全部', items.length],
    ]
    const shown = items.filter(item => allowed[filter].includes(item.tier))
    const list = chapters.map(chapter => {
      const group = shown.filter(item => item.chapter === chapter.id).sort((a, b) => tierKeys.indexOf(a.tier) - tierKeys.indexOf(b.tier) || byMastery(a, b))
      return group.length ? `<div class="target-group"><h3>${chapter.name}<small>${group.length} 项</small></h3>${targetList(group, false, context)}</div>` : ''
    }).join('')
    return `<div class="filter-tabs" aria-label="题型档位">${options.map(([key, label, count]) =>
      `<button type="button" data-action="target-filter" data-context="${context}" data-value="${key}" data-focus="filter-${context}-${key}" aria-pressed="${filter === key}">${label}<small>${count}</small></button>`).join('')}
      </div><div class="target-groups">${list || '<p class="empty-note">这组当前没有题型。</p>'}</div>`
  }

  function rosterOverview(rows, examScope) {
    const title = `<header class="inspector-head roster-summary-head"><div><h2 id="roster-title">名单总览</h2><p>当前筛选 · ${rows.length} 人</p></div></header>`
    if (!rows.length) return `<aside class="inspector roster-inspector" aria-labelledby="roster-title">${title}<div class="inspector-body"><p class="empty-note">当前筛选下没有学生可汇总。</p></div></aside>`

    const coverage = { weak: 0, unsteady: 0, stable: 0, insufficient: 0, unobserved: 0 }
    const movement = { up: 0, flat: 0, down: 0, insufficient: 0 }
    const byTarget = new Map()
    for (const { student, standing } of rows) {
      const counts = countsFor(student.items)
      const group = counts.weak ? 'weak' : counts.unsteady ? 'unsteady' : counts.stable ? 'stable' : student.items.length ? 'insufficient' : 'unobserved'
      coverage[group] += 1
      const change = standing?.trend
      const status = change == null ? 'insufficient' : change >= 15 ? 'up' : change <= -15 ? 'down' : 'flat'
      movement[status] += 1
      for (const item of student.items) {
        const target = byTarget.get(item.id) ?? { item, weak: 0, concern: 0, observed: 0 }
        target.observed += 1
        if (item.tier === 'weak') target.weak += 1
        if (item.tier === 'weak' || item.tier === 'unsteady') target.concern += 1
        byTarget.set(item.id, target)
      }
    }
    const segments = [['weak', '有明显薄弱'], ['unsteady', '仅还不稳'], ['stable', '未检出需关注项'], ['insufficient', '仅证据不足'], ['unobserved', '暂无作答']]
      .filter(([key]) => coverage[key])
    const meter = `<div class="meter roster-meter" aria-hidden="true">${segments.map(([key]) => `<span class="fill-${key}" style="width:${coverage[key] / rows.length * 100}%"></span>`).join('')}</div>`
    const legend = `<ul class="roster-legend">${segments.map(([key, label]) => `<li><i class="fill-${key}" aria-hidden="true"></i>${label} <strong>${coverage[key]}</strong></li>`).join('')}</ul>`
    const common = [...byTarget.values()].filter(target => target.concern >= 2)
      .sort((a, b) => b.concern - a.concern || b.weak - a.weak || b.observed - a.observed || a.item.id.localeCompare(b.item.id)).slice(0, 3)
    const commonSection = common.length ? `<section aria-label="共同关注题型"><div class="inspector-subhead"><h3>共同关注题型</h3><span>需关注 / 有作答</span></div>
      <ul class="roster-targets">${common.map(({ item, concern, observed }) => `<li><span>${item.title}<small>${chapterOf(item).name}</small></span><span><strong>${concern}</strong> / ${observed} 人</span></li>`).join('')}</ul></section>` : ''
    const metrics = [['up', '上升'], ['flat', '持平'], ['down', '下滑'], ['insufficient', '场次不足']]
    return `<aside class="inspector roster-inspector" aria-labelledby="roster-title">${title}<div class="inspector-body">
      <section aria-label="需关注学生"><div class="inspector-subhead"><h3>需关注学生</h3><span>本册题型</span></div>
        <p class="roster-total"><strong>${coverage.weak + coverage.unsteady}</strong> / ${rows.length} 人</p>${meter}${legend}</section>
      ${commonSection}
      <section aria-label="近期位次"><div class="inspector-subhead"><h3>近期位次</h3><span>${examScope}</span></div>
        <dl class="roster-movement">${metrics.map(([key, label]) => `<div><dt>${label}</dt><dd class="${key === 'up' ? 'tone-stable' : key === 'down' ? 'tone-weak' : ''}">${movement[key]} <small>人</small></dd></div>`).join('')}</dl></section>
      </div></aside>`
  }

  return {
    icon, pct, action, chapterOf, statusOf, standingTone, statusTag, attention, trend, sparkline, attendance,
    examSummary, distribution, priority, inline, chapterDetail, targetBrowser, rosterOverview,
  }
})()
