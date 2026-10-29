// 版式 B：左名单 · 右出卷单
App.VARIANTS.B.render = () => {
  const { state, esc, h } = App
  const P = window.PROTO
  const list = App.visible()
  const n = state.selected.size
  const basis = App.statsStudents()
  const lo = state.scoreMin == null ? '' : String(Math.round(state.scoreMin * 100))
  const hi = state.scoreMax == null ? '' : String(Math.round(state.scoreMax * 100))
  const chipOn = (a, b) => lo === a && hi === b
  const isCustom = (lo !== '' || hi !== '') && !chipOn('', '60') && !chipOn('60', '80') && !chipOn('80', '')

  const stRow = s => `<div class="vb-row${state.selected.has(s.id) ? ' is-sel' : ''}" data-action="toggle-student" data-id="${s.id}">
      <input type="checkbox" ${state.selected.has(s.id) ? 'checked' : ''} tabindex="-1">
      <span class="nm">${esc(s.name)}</span><span class="cd">${s.code}${state.sort === 'class' ? '' : ` · ${s.cls}`}</span>
      <span class="tail">${h.scorePill(s)}<span class="wk${App.weakCount(s) ? '' : ' zero'}">薄弱 ${App.weakCount(s)}</span>
      <button type="button" class="icon-btn" data-action="drawer" data-id="${s.id}" title="概况">ⓘ</button></span>
    </div>`

  let roster
  if (state.sort === 'class') {
    roster = ['9班', '10班'].filter(cls => !state.classId || state.classId === cls).map(cls => {
      const inCls = list.filter(s => s.cls === cls)
      if (!inCls.length) return ''
      const selN = inCls.filter(s => state.selected.has(s.id)).length
      const all = selN === inCls.length
      return `<div class="vb-group">${cls} · ${inCls.length} 人 · 已选 ${selN}
        <button type="button" class="btn btn-ghost" data-action="group-toggle" data-cls="${cls}">${all ? '取消本班' : '全选本班'}</button></div>
      <div class="vb-grid">${inCls.map(stRow).join('')}</div>`
    }).join('')
  } else roster = `<div class="vb-grid">${list.map(stRow).join('')}</div>`

  const selStudents = [...state.selected].map(id => P.students.find(s => s.id === id))
    .sort(App.byClass)
  const shown = state.namesExpanded ? selStudents : selStudents.slice(0, 8)
  const chips = shown.map(s => `<span class="nc">${esc(s.name)}<button type="button" data-action="chip-x" data-id="${s.id}" aria-label="移除">×</button></span>`).join('')
    + (selStudents.length > shown.length ? `<button type="button" class="chip" data-action="names-expand">+${selStudents.length - shown.length} 人</button>` : '')
    + (state.namesExpanded && selStudents.length > 8 ? `<button type="button" class="chip" data-action="names-expand">收起</button>` : '')

  const chRow = (c, unlearned) => {
    const st = App.chapterChecked(c)
    const cs = App.chapterStats(basis, c)
    const open = state.expanded.has(c.id)
    const chCnt = cs.total ? (cs.weak ? `明显薄弱 ${cs.weak} 人` : '') : '无作答'
    return `<div class="tree-ch${unlearned ? ' is-unlearned' : ''}">
        <span class="rsl"><input type="checkbox" data-action="ch" data-id="${c.id}" ${st === 'yes' ? 'checked' : ''}${st === 'partial' ? ' data-ind="1"' : ''}>
        <span>${esc(c.label)}${unlearned ? ' <small class="muted">未学</small>' : ''}</span></span>
        ${h.tierBar(cs)}<span class="cnt${cs.total ? '' : ' none'}">${chCnt}</span>
        <button type="button" class="caret" data-action="expand" data-id="${c.id}">${open ? '▾' : '▸'}</button></div>
      ${open ? c.sections.map(s => {
        const ss = App.sectionStats(basis, s)
        const sCnt = ss.total ? (ss.weak ? `明显薄弱 ${ss.weak} 人` : '') : '无作答'
        const tOpen = state.typeExpanded.has(s.id)
        return `<div class="tree-sec${unlearned ? ' is-unlearned' : ''}">
            <span class="rsl"><input type="checkbox" data-action="sec" data-id="${s.id}" ${state.range.has(s.id) || st === 'yes' ? 'checked' : ''}>
            <span>${s.code} ${esc(s.label)}</span></span>
            ${h.tierBar(ss)}<span class="cnt${ss.total ? '' : ' none'}">${sCnt}</span>
            ${s.typeIds && s.typeIds.length ? `<button type="button" class="caret" data-action="type-expand" data-id="${s.id}">${tOpen ? '▾' : '▸'}</button>` : '<span></span>'}</div>
          ${tOpen ? (s.typeIds || []).map(tid => { const t = P.types.find(x => x.id === tid); const ts = App.typeStats(basis, t)
            return `<div class="tree-type">${esc(t.name)}<span class="cnt">明显薄弱 ${ts.weak} · 还不稳 ${ts.unsteady}</span></div>` }).join('') : ''}`
      }).join('') : ''}`
  }

  const unlearned = P.chapters.filter(c => !c.learned)
  const rangeTree = P.chapters.filter(c => c.learned).map(c => chRow(c, false)).join('')
    + (unlearned.length ? (state.unlearnedOpen
      ? `<div class="unlearned-fold" data-action="unlearned">未学章节（${unlearned.length}）▾ 收起</div>${unlearned.map(c => chRow(c, true)).join('')}`
      : `<div class="unlearned-fold" data-action="unlearned">未学章节（${unlearned.length}）▸</div>`) : '')

  const r = state.rules[state.purpose]
  const step3 = state.purpose === 'wrong_book'
    ? h.wrongBookBlock()
    : `${h.seg('mode', [['individual', '一人一卷'], ['shared', '多人同卷']], 'seg-full')}
       <div class="grid2">
         <label>${App.countLabel()}<input class="inp inp-num" type="number" data-change="rule" data-field="questionCount" value="${App.num(r.questionCount)}" data-focus-id="b-q"><small>${App.countCap()}</small></label>
         <label>难度上限<input class="inp inp-num" type="number" data-change="rule" data-field="difficultyMax" value="${App.num(r.difficultyMax)}" data-focus-id="b-d"><small>1–10 级</small></label>
       </div>
       <details class="rules"><summary>选题细则</summary>${h.ruleRows()}</details>`

  const allSel = list.length && list.every(s => state.selected.has(s.id))
  return `<div class="vb">
    <section class="panel vb-left">
      <div class="vb-head"><strong>学生</strong><span class="cap">筛出 ${list.length} · 已选 ${n}</span>
        <span class="sp"><button type="button" class="btn btn-ghost" data-action="toggle-filtered">${allSel ? '取消勾选这 ' : '勾选这 '}${list.length} 人</button>
        <button type="button" class="btn btn-ghost" data-action="clear-selected" ${n ? '' : 'disabled'}>清空</button></span></div>
      <div class="vb-f1">
        <input class="inp" data-input="search" data-focus-id="search" placeholder="检索姓名／学号" value="${esc(state.search)}">
        ${[['', '全部'], ['9班', '9班'], ['10班', '10班']].map(([v, l]) =>
          `<button type="button" class="chip${state.classId === v ? ' is-on' : ''}" data-action="seg" data-field="classId" data-val="${v}">${l}</button>`).join('')}
      </div>
      <div class="vb-f2"><span>得分率</span>
        ${[['', '', '不限'], ['', '60', '<60%'], ['60', '80', '60–80%'], ['80', '', '≥80%']].map(([a, b, l]) =>
          `<button type="button" class="chip${chipOn(a, b) ? ' is-on' : ''}" data-action="score-preset" data-min="${a}" data-max="${b}">${l}</button>`).join('')}
        <button type="button" class="chip${state.scoreCustom || isCustom ? ' is-on' : ''}" data-action="score-custom">自定义</button>
        ${state.scoreCustom || isCustom ? `<input class="inp inp-num" data-role="smin" value="${lo}" placeholder="不限">% 至 <input class="inp inp-num" data-role="smax" value="${hi}" placeholder="不限">% <button type="button" class="btn" data-action="score-apply">应用</button>` : ''}
        ${state.rangeError ? `<span class="warn-text" style="font-size:12px">${state.rangeError}</span>` : ''}
        <span style="flex:1"></span>
        <label class="ck"><input type="checkbox" data-change="only-weak" ${state.onlyWeak ? 'checked' : ''}>只看明显薄弱</label>
        <select class="inp" data-change="sort-sel" aria-label="排序">
          ${[['class', '班级学号'], ['scoreAsc', '得分率↑'], ['scoreDesc', '得分率↓'], ['weak', '明显薄弱多']].map(([v, l]) =>
            `<option value="${v}" ${state.sort === v ? 'selected' : ''}>${l}</option>`).join('')}
        </select>
      </div>
      <div class="vb-roster" data-scroll-key="b-roster">${roster || '<p class="cap" style="padding:12px">没有符合筛选条件的学生。</p>'}</div>
    </section>
    <section class="panel vb-right">
      <div class="vb-sheet" data-scroll-key="b-sheet">
        <div class="vb-block"><div class="vb-btitle"><span class="no">1</span>学生 · 已选 ${n} 人</div>
          ${n ? `<div class="namechips">${chips}</div>` : '<p class="cap">从左侧名单勾选学生。</p>'}</div>
        <div class="vb-block"><div class="vb-btitle"><span class="no">2</span>训练范围
            ${h.pop('b-legend', `<button type="button" class="icon-btn" data-action="pop" data-pop="%POP%" title="图例">ⓘ</button>`,
              `<div class="pop-title">图例</div><p class="note" style="max-width:280px">${h.legend()}<br>每人取该节最弱档位；无作答证据的小节人数不计入。未学章节没有证据，也可勾选进训练范围。</p>`, 'right')}
            <span class="sp"><button type="button" class="btn btn-ghost" data-action="range-learned">全选已学</button>
            <button type="button" class="btn btn-ghost" data-action="range-clear">清空</button></span></div>
          <p class="basis">${App.basisText()}；统计随名单联动</p>
          ${rangeTree}</div>
        <div class="vb-block"><div class="vb-btitle"><span class="no">3</span>出卷方式</div>
          ${h.seg('purpose', [['training', '训练卷'], ['handout', '刷题讲义'], ['wrong_book', '错题本']], 'seg-full')}
          <p class="note">${App.purposeNote()}</p>
          ${step3}</div>
      </div>
      <div class="vb-foot">${h.blockedCaption()}${h.primary()}</div>
    </section>
  </div>`
}
