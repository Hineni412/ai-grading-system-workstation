(() => {
  const { students, chapters, tiers, countsFor, standing } = DEMO
  const { icon, pct, action, chapterOf, standingTone, statusTag } = VIEW
  const variants = ['A', 'B', 'C']
  const hashVariant = new URLSearchParams(location.hash.slice(1)).get('variant')
  const queryVariant = new URLSearchParams(location.search).get('variant')
  const initialVariant = variants.find(key => key === (hashVariant ?? queryVariant)) ?? 'C'
  const state = {
    variant: initialVariant,
    student: initialVariant === 'C' ? '' : 'focus',
    scope: 'all',
    sort: 'place',
    sortDirection: -1,
    pane: 'overview',
    paneFilter: 'focus',
    checked: new Set(),
    exams: new Map(),
  }

  const workspace = document.querySelector('#workspace')
  const selection = document.querySelector('#selection')
  const examScope = document.querySelector('#exam-scope')
  const classFilter = document.querySelector('#class-filter')
  const search = document.querySelector('#student-search')
  const dialog = document.querySelector('#details')
  const dialogBody = document.querySelector('#dialog-body')
  const byId = id => students.find(student => student.id === id)
  let rows = []
  let dialogState = null
  let dialogReturnFocus = null

  function attemptsFor(student) {
    return state.scope === 'recent' ? student.attempts.slice(-3) : student.attempts
  }

  function sortValue(row) {
    switch (state.sort) {
      case 'trend': return row.standing?.trend ?? null
      case 'focus': {
        const counts = countsFor(row.student.items)
        return counts.weak + counts.unsteady
      }
      case 'stuck': return row.student.stuck
      default: return row.standing?.avg ?? null
    }
  }

  function currentRows() {
    const query = search.value.trim().toLowerCase()
    return students.filter(student =>
      (classFilter.value === 'all' || student.classId === classFilter.value) &&
      (student.name.includes(query) || student.code.toLowerCase().includes(query)),
    ).map(student => {
      const attempts = attemptsFor(student)
      return { student, attempts, standing: standing(attempts) }
    }).sort((a, b) => {
      const left = sortValue(a)
      const right = sortValue(b)
      if (left === right) return a.student.code.localeCompare(b.student.code)
      if (left === null) return 1
      if (right === null) return -1
      return (left - right) * state.sortDirection
    })
  }

  function sortHead(label, key) {
    const active = state.sort === key
    const direction = state.sortDirection === -1 ? 'descending' : 'ascending'
    const svg = active ? `<span aria-hidden="true">${direction === 'descending' ? '↓' : '↑'}</span>` : icon('sort')
    return `<th scope="col"${active ? ` aria-sort="${direction}"` : ''}>
      <button type="button" class="sort-button" data-action="sort" data-value="${key}" data-focus="sort-${key}" aria-label="按${label}排序">${label}${svg}</button></th>`
  }

  function studentCheck(student) {
    const { id, name } = student
    return `<input type="checkbox" data-check="${id}" data-focus="check-${id}" aria-label="勾选 ${name}"${state.checked.has(id) ? ' checked' : ''}>`
  }

  function studentButton(student, open) {
    const { id, name, code } = student
    const toggle = state.variant === 'C' ? 'panel' : open ? 'down' : 'right'
    return `<button type="button" class="student-toggle" data-action="student" data-value="${id}" data-focus="student-${id}"
      aria-expanded="${open}"${open ? ' aria-controls="selected-detail"' : ''}>${icon(toggle)}
      <span class="student-identity"><strong>${name}</strong><small>${code}</small></span></button>`
  }

  function table(selected) {
    let lastTier = ''
    const lines = rows.map(row => {
      const { student, attempts, standing: place } = row
      const open = selected === student.id
      const tier = place?.tier ?? '场次不足'
      const divider = state.sort === 'place' && tier !== lastTier ? `<tr class="group-row"><td colspan="9">${tier}</td></tr>` : ''
      lastTier = tier
      const rank = place ? `<div class="rank-line" title="平均位次百分位 ${pct(place.avg)} · 综合第 ${place.rank} / 91 名">
        <span class="rank-track" aria-hidden="true"><i style="--position:${pct(place.avg)}"></i></span><span>第 ${place.rank}</span></div>` : ''
      const count = student.stuck
      const description = count == null ? '本学期反复卡点尚未发布' : `${count} 个反复卡点`
      const stuck = count !== 0 ? `<button type="button" class="text-button stuck-count ${count == null ? 'muted' : 'tone-weak'}" data-action="stuck"
         data-value="${student.id}" data-focus="stuck-${student.id}" aria-label="${student.name} · ${description}，查看卡点链路" title="${description}">${count ?? '—'}</button>` : ''
      const line = `<tr class="student-row${open ? ' is-open' : ''}" data-row="${student.id}">
        <td>${studentCheck(student)}</td><td>${studentButton(student, open)}</td>
        <td>${student.classId} 班</td>
        <td><span class="tier ${standingTone[tier] ?? ''}">${tier}</span></td>
        <td>${rank}</td><td>${VIEW.sparkline(attempts)}</td><td>${VIEW.trend(place)}</td>
        <td>${VIEW.attention(student, state.variant)}</td><td>${stuck}</td></tr>`
      if (!open || state.variant === 'C') return divider + line
      const detail = state.variant === 'A' ? VIEW.inline(student, attempts, state.exams.get(student.id)) : VIEW.chapterDetail(student, attempts)
      return `${divider}${line}<tr class="expanded-row"><td colspan="9">${detail}</td></tr>`
    }).join('')
    return `<div class="table-frame"><table class="standing" aria-label="学生学情">
      <colgroup><col class="col-check"><col class="col-name"><col class="col-class"><col class="col-tier"><col class="col-place">
        <col class="col-spark"><col class="col-trend"><col class="col-attention"><col class="col-stuck"></colgroup>
      <thead><tr><th scope="col" aria-label="勾选学生"></th><th scope="col">学生</th><th scope="col">班级</th><th scope="col">档次</th>
        ${sortHead('位置', 'place')}<th scope="col">各场走势</th>${sortHead('最近', 'trend')}${sortHead('学情关注', 'focus')}${sortHead('反复卡点', 'stuck')}
      </tr></thead><tbody>${lines || '<tr><td class="empty-rows" colspan="9">当前筛选下没有匹配的学生。</td></tr>'}</tbody></table></div>`
  }

  function defaultFilter(items) {
    return items.some(item => item.tier === 'weak' || item.tier === 'unsteady') ? 'focus' : 'all'
  }

  function examsSection(student, attempts, context) {
    return `<section aria-label="各场位置">
      <div class="inspector-subhead"><h3>各场位置</h3><span>同场位次百分位</span></div>
      ${VIEW.attendance(attempts)}${VIEW.examSummary(student, attempts, state.exams.get(student.id), context)}</section>`
  }

  function inspector(row) {
    const { student, attempts, standing: place } = row
    const current = rows.indexOf(row)
    const overview = `<section aria-label="本册题型">
      <div class="inspector-subhead"><h3>本册题型</h3>${student.items.length ? `<span>有作答 ${student.items.length} 项</span>` : ''}</div>
      ${student.items.length ? VIEW.distribution(student) + VIEW.priority(student, 'pane') : '<p class="empty-note">本册暂无题型作答。</p>'}
    </section>${examsSection(student, attempts, 'pane')}`
    const types = student.items.length ? VIEW.targetBrowser(student.items, state.paneFilter, 'pane') : '<p class="empty-note">本册暂无题型作答。</p>'
    const examDetail = examsSection(student, attempts, 'pane')
    const tabs = [['overview', '概览'], ['types', '全部题型'], ['exams', '各场位置']]
    return `<aside class="inspector" id="selected-detail" aria-label="${student.name}的学情档案">
      <header class="inspector-head"><div><h2>${student.name}</h2><p>${student.code} · ${student.classId} 班 · ${place?.tier ?? '场次不足'}</p></div>
        <button type="button" class="icon-button" data-action="close-pane" data-focus="close-pane" aria-label="返回名单总览">${icon('close')}</button></header>
      <div class="pane-tabs" aria-label="个人学情内容">${tabs.map(([key, label]) => `<button type="button" data-action="pane-tab"
        data-value="${key}" data-focus="pane-${key}" aria-pressed="${key === state.pane}">${label}</button>`).join('')}</div>
      <div class="inspector-body">${{ overview, types, exams: examDetail }[state.pane]}</div>
      <footer class="inspector-foot">
        <button type="button" class="text-button" data-action="move-student" data-value="-1" data-focus="previous-student"${current ? '' : ' disabled'}>${icon('left')}上一名</button>
        <span>${current + 1} / ${rows.length}</span>
        ${action('卡点链路', 'stuck', 'pane-stuck', student.id)}
        <button type="button" class="text-button" data-action="move-student" data-value="1" data-focus="next-student"${current < rows.length - 1 ? '' : ' disabled'}>下一名${icon('right')}</button>
      </footer></aside>`
  }

  function restoreFocus(scope, key) {
    if (key) scope.querySelector(`[data-focus="${key}"]`)?.focus({ preventScroll: true })
  }

  function render(resetPaneScroll = false, desiredFocus = '') {
    const focus = desiredFocus || document.activeElement?.dataset.focus
    const scrollTop = resetPaneScroll ? 0 : workspace.querySelector('.inspector-body')?.scrollTop ?? 0
    const previousTable = workspace.querySelector('.table-frame')
    const tableTop = previousTable?.scrollTop ?? 0
    const tableLeft = previousTable?.scrollLeft ?? 0
    rows = currentRows()
    const row = rows.find(({ student }) => student.id === state.student)
    const hasSidebar = state.variant === 'C'
    const sidebar = !hasSidebar ? '' : row ? inspector(row)
      : VIEW.rosterOverview(rows, state.scope === 'recent' ? '最近 3 场' : `本学期 ${DEMO.exams.length} 场`)
    document.body.classList.toggle('prototype-docked', hasSidebar)
    workspace.className = `workspace${hasSidebar ? ' has-inspector' : ''}`
    workspace.innerHTML = table(row?.student.id) + sidebar
    const tableFrame = workspace.querySelector('.table-frame')
    tableFrame.scrollTop = tableTop
    tableFrame.scrollLeft = tableLeft
    if (hasSidebar) workspace.querySelector('.inspector-body').scrollTop = scrollTop
    document.querySelector('#result-count').textContent = `显示 ${rows.length} 人`
    selection.innerHTML = state.checked.size ? `<span>已勾选 ${state.checked.size} 人</span>
      <button type="button" class="button primary" data-action="training" data-focus="training">出训练</button>` : ''
    document.querySelectorAll('[data-case]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.case === row?.student.id)))
    document.querySelectorAll('[data-variant]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.variant === state.variant)))
    restoreFocus(document, focus)
  }

  function setVariant(next) {
    if (next === state.variant) return
    state.variant = next
    const url = new URL(location.href)
    url.hash = ''
    url.searchParams.set('variant', next)
    try {
      history.replaceState(null, '', url)
    } catch (error) {
      if (error.name !== 'SecurityError' || location.protocol !== 'file:') throw error
      history.replaceState(null, '', `#variant=${next}`)
    }
    render()
  }

  function stepVariant(step) {
    const index = variants.indexOf(state.variant)
    setVariant(variants[(index + step + variants.length) % variants.length])
  }

  function selectStudent(id, keepPane = false) {
    state.student = id
    state.paneFilter = defaultFilter(byId(id).items)
    if (!keepPane) state.pane = 'overview'
    render(true)
  }

  function revealStudent(id) {
    const row = workspace.querySelector(`[data-row="${id}"]`)
    row?.scrollIntoView({ block: 'nearest' })
  }

  function closePane() {
    const previous = state.student
    state.student = ''
    render(true, `student-${previous}`)
  }

  function stuckEvidence(student) {
    if (student.stuck === null) return '<p class="empty-note">本学期反复卡点尚未发布。</p>'
    if (student.stuck === 0) return '<p class="empty-note">已发布的本学期链路中没有反复卡点。</p>'
    const steps = ['确定函数图象中点的坐标', '从已知条件列等量关系', '识别互相垂直的两条线段',
      '把点坐标代入函数表达式', '方程两边同乘后再消元']
    const exams = student.attempts.filter(exam => exam.status === 'taken')
    return `<p class="empty-note">本学期同一步骤或知识点，在至少 2 道小问独立失分。</p>
      <ul class="stuck-list">${steps.slice(0, student.stuck).map((label, index) => {
        const first = exams[index % (exams.length - 1)]
        const second = exams.at(-1)
        return `<li><strong>${label}</strong><span>${first.name} · 第 ${17 + index} 题（2）　${second.name} · 第 ${19 + index} 题（1）</span></li>`
      }).join('')}</ul>`
  }

  function dialogContent(panel) {
    if (panel.kind === 'training') {
      const selected = students.filter(student => state.checked.has(student.id))
      const list = selected.map(student => `<li><b>${student.name}</b><small>${student.code} · ${student.classId} 班</small></li>`).join('')
      return { context: '出训练 · 预选名单演示', title: `已勾选 ${selected.length} 人`, body: `<ul class="training-list">${list}</ul>` }
    }
    const student = byId(panel.student)
    const context = `${student.name} · ${student.classId} 班`
    if (panel.kind === 'stuck') return { context, title: '反复卡点', body: stuckEvidence(student) }
    if (panel.kind === 'exam') {
      const attempts = attemptsFor(student)
      return { context, title: state.scope === 'all' ? '本学期各场位置' : '最近 3 场位置', body: examsSection(student, attempts, 'dialog') }
    }
    if (panel.kind === 'target') {
      const item = student.items.find(entry => entry.id === panel.item)
      const chapter = chapterOf(item)
      const back = panel.back ? action('返回题型列表', 'back-to-items', 'dialog-back') : ''
      return { context: `${context} · ${chapter.label} ${chapter.name}`, title: item.title,
        body: `${back}<dl class="item-facts"><div><dt>学情档位</dt><dd>${statusTag(item.tier)}</dd></div>
          <div><dt>掌握度</dt><dd>${pct(item.mastery)}</dd></div>
          <div><dt>作答记录</dt><dd>${item.observations} 处</dd></div><div><dt>全对</dt><dd>${item.correct} 处</dd></div></dl>` }
    }
    const chapter = chapters.find(entry => entry.id === panel.chapter)
    const items = chapter ? student.items.filter(item => item.chapter === chapter.id) : student.items
    return { context, title: chapter ? `${chapter.label} ${chapter.name}` : '本册全部题型', body: VIEW.targetBrowser(items, panel.filter, 'dialog') }
  }

  function renderDialog(preferredFocus = '') {
    const { context, title, body } = dialogContent(dialogState)
    document.querySelector('#dialog-context').textContent = context
    document.querySelector('#dialog-title').textContent = title
    dialogBody.innerHTML = body
    restoreFocus(dialogBody, preferredFocus)
  }

  function openDialog(panel) {
    if (!dialog.open) dialogReturnFocus = document.activeElement
    dialogState = panel
    renderDialog()
    dialogBody.scrollTop = 0
    if (!dialog.open) dialog.showModal()
    else dialog.querySelector('form button').focus({ preventScroll: true })
  }

  function openItems(chapter = null) {
    const student = byId(state.student)
    const items = chapter ? student.items.filter(item => item.chapter === chapter) : student.items
    openDialog({ kind: 'items', student: student.id, chapter, filter: defaultFilter(items) })
  }

  function showTarget(id, focusKey) {
    const previous = dialog.open && dialogState.kind === 'items' ? dialogState : null
    if (previous) {
      previous.scroll = dialogBody.scrollTop
      previous.focus = focusKey
    }
    openDialog({ kind: 'target', student: previous?.student ?? state.student, item: id, back: previous })
  }

  document.addEventListener('click', event => {
    if (event.target === dialog) { dialog.close(); return }
    const button = event.target.closest('[data-action]')
    if (!button) {
      const row = event.target.closest('[data-row]')
      if (row && !event.target.closest('button, input')) {
        if (state.student === row.dataset.row) closePane()
        else selectStudent(row.dataset.row)
      }
      return
    }
    const { action: name, value, focus, chart, student, variant, context } = button.dataset
    switch (name) {
      case 'variant': setVariant(variant); break
      case 'previous-variant': stepVariant(-1); break
      case 'next-variant': stepVariant(1); break
      case 'case':
        search.value = ''
        classFilter.value = 'all'
        selectStudent(button.dataset.case)
        revealStudent(button.dataset.case)
        break
      case 'student':
        if (state.student === value) closePane()
        else selectStudent(value)
        break
      case 'close-pane': closePane(); break
      case 'move-student': {
        const index = rows.findIndex(row => row.student.id === state.student)
        const next = rows[index + Number(value)]
        if (next) { selectStudent(next.student.id, true); revealStudent(next.student.id) }
        break
      }
      case 'sort':
        state.sortDirection = state.sort === value ? -state.sortDirection : -1
        state.sort = value
        render()
        break
      case 'exam':
        state.exams.set(student, Number(value))
        if (chart === 'dialog') renderDialog(focus)
        else render()
        break
      case 'pane-tab':
        state.pane = value
        render(true, `pane-${value}`)
        break
      case 'target-filter':
        if (context === 'dialog') {
          dialogState.filter = value
          renderDialog(focus)
          dialogBody.scrollTop = 0
        } else {
          state.paneFilter = value
          render(true)
        }
        break
      case 'targets': openItems(); break
      case 'chapter': openItems(Number(value)); break
      case 'exam-dialog': openDialog({ kind: 'exam', student: state.student }); break
      case 'stuck': openDialog({ kind: 'stuck', student: value }); break
      case 'target': showTarget(value, focus); break
      case 'back-to-items':
        dialogState = dialogState.back
        renderDialog(dialogState.focus)
        dialogBody.scrollTop = dialogState.scroll
        break
      case 'training': openDialog({ kind: 'training' }); break
    }
  })

  dialog.addEventListener('close', () => {
    dialogState = null
    dialogReturnFocus?.focus({ preventScroll: true })
  })

  examScope.addEventListener('change', () => { state.scope = examScope.value; render() })
  classFilter.addEventListener('change', () => render())
  search.addEventListener('input', () => render())
  workspace.addEventListener('change', event => {
    const checkbox = event.target.closest('[data-check]')
    if (!checkbox) return
    if (checkbox.checked) state.checked.add(checkbox.dataset.check)
    else state.checked.delete(checkbox.dataset.check)
    render()
  })

  document.addEventListener('keydown', event => {
    if (event.defaultPrevented || event.altKey || event.metaKey || event.ctrlKey || dialog.open) return
    if (event.target.closest('input, select, textarea, [contenteditable="true"]')) return
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault()
      stepVariant(event.key === 'ArrowLeft' ? -1 : 1)
    } else if (event.key === 'Escape' && state.variant === 'C' && workspace.querySelector('#selected-detail')) {
      closePane()
    }
  })

  render()
})()
