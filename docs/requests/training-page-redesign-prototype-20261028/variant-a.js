// 版式 A：名单表 + 底部出卷条
App.VARIANTS.A.render = () => {
  const { state, esc, pct, h } = App
  const P = window.PROTO
  const list = App.visible()
  const n = state.selected.size
  const basis = App.statsStudents()

  const sortMark = v => {
    if (v === 'score' && state.sort === 'scoreAsc') return ' <span class="arrow">▲</span>'
    if (v === 'score' && state.sort === 'scoreDesc') return ' <span class="arrow">▼</span>'
    if (v === 'weak' && state.sort === 'weak') return ' <span class="arrow">▼</span>'
    return ''
  }
  const allSel = list.length && list.every(s => state.selected.has(s.id))
  const someSel = !allSel && list.some(s => state.selected.has(s.id))

  const rangePop = `
    <div class="pop-title">训练范围</div>
    <div class="rp-tools">
      <button type="button" class="btn" data-action="range-learned">全选已学</button>
      <button type="button" class="btn" data-action="range-clear">清空</button>
    </div>
    <div class="rp-legend">${h.legend()}</div>
    <p class="basis">${App.basisText()}</p>
    ${P.chapters.map(c => {
      const st = App.chapterChecked(c)
      return `<div class="rp-ch${c.learned ? '' : ' is-unlearned'}"><input type="checkbox" data-action="ch" data-id="${c.id}" ${st === 'yes' ? 'checked' : ''}${st === 'partial' ? ' data-ind="1"' : ''}>${esc(c.label)}${c.learned ? '' : '<span class="unl">未学</span>'}</div>
      ${c.sections.map(s => {
        const ss = App.sectionStats(basis, s)
        const cnt = ss.total ? (ss.weak ? `明显薄弱 ${ss.weak} 人` : '') : '无作答'
        return `<div class="rp-sec${c.learned ? '' : ' is-unlearned'}"><span class="rsl"><input type="checkbox" data-action="sec" data-id="${s.id}" ${state.range.has(s.id) || st === 'yes' ? 'checked' : ''}><span>${s.code} ${esc(s.label)}</span></span>${h.tierBar(ss)}<span class="cnt${ss.total ? '' : ' none'}">${cnt}</span></div>`
      }).join('')}`
    }).join('')}`

  const rows = list.map(s => {
    const w = App.weakCount(s), u = App.unsteadyCount(s)
    const tw = App.topWeakTypes(s)
    const band = s.score == null ? '' : s.score >= 0.8 ? 'hi' : s.score >= 0.6 ? 'mid' : 'lo'
    return `<tr data-action="toggle-student" data-id="${s.id}" class="${state.selected.has(s.id) ? 'is-sel' : ''}">
      <td><input type="checkbox" ${state.selected.has(s.id) ? 'checked' : ''} tabindex="-1"></td>
      <td style="font-weight:500">${esc(s.name)}</td>
      <td>${s.cls}</td>
      <td class="num muted">${s.code}</td>
      <td class="r">${pct(s.score)}${s.score == null ? '' : ` <span class="score-bar ${band}"><i style="width:${Math.round(s.score * 100)}%"></i></span>`}</td>
      <td class="r">${w ? `<span class="weak-n">${w}</span>` : '<span class="muted">–</span>'}</td>
      <td class="r">${u ? `<span class="unst-n">${u}</span>` : '<span class="muted">–</span>'}</td>
      <td><span class="weak-chips">${tw.names.map(t => `<span>${esc(t)}</span>`).join('')}${tw.extra ? `<em>+${tw.extra}</em>` : ''}</span></td>
      <td><button type="button" class="btn btn-ghost" style="height:26px;padding:0 8px" data-action="drawer" data-id="${s.id}">概况</button></td>
    </tr>`
  }).join('')

  const r = state.rules[state.purpose]
  const names = [...state.selected].map(id => P.students.find(s => s.id === id))
    .sort(App.byClass).slice(0, 3).map(s => s.name).join('、')
  const dockCaption = (() => {
    const b = App.blockedReason()
    if (b) return `<span class="warn-text cap">${b}</span>`
    if (state.purpose === 'wrong_book') return `<span class="cap">${n} 份 Word · 已选 ${state.wrongBook.exams.size} 场考试</span>`
    const pl = App.paperLabel()
    return `<span class="cap">${state.mode === 'individual' ? `将生成 ${n} 份${pl}` : `${n} 人共用 1 份${pl}`}</span>`
  })()
  const examPop = `<div class="pop-title">本学期考试</div><div class="exam-list">${P.exams.map(e =>
    `<label class="ck"><input type="checkbox" data-change="wb-exam" data-id="${e.id}" ${state.wrongBook.exams.has(e.id) ? 'checked' : ''}>${e.name}<small>已选学生错题 ${App.examWrong(e.id, [...state.selected].map(id => P.students.find(s => s.id === id)))} 道</small></label>`).join('')}</div>`

  const dockMid = state.purpose === 'wrong_book'
    ? `${h.pop('a-exams', `<button type="button" class="drop-btn${state.wrongBook.exams.size ? '' : ' warn'}" data-action="pop" data-pop="%POP%">考试：已选 ${state.wrongBook.exams.size} 场 ▾</button>`, examPop, 'up')}
       <label class="ck"><input type="checkbox" data-change="wb-opt" data-field="source" ${state.wrongBook.source ? 'checked' : ''}>标注来源</label>
       <label class="ck"><input type="checkbox" data-change="wb-opt" data-field="space" ${state.wrongBook.space ? 'checked' : ''}>留作答空白</label>`
    : `${h.seg('mode', [['individual', '一人一卷'], ['shared', '多人同卷']])}
       <span class="fld">${App.countLabel().replace('题数上限', '').replace('题数', '')}<input class="inp inp-num" style="width:56px" type="number" data-change="rule" data-field="questionCount" value="${App.num(r.questionCount)}" data-focus-id="dock-q">题</span>
       <span class="fld">难度 ≤<input class="inp inp-num" style="width:52px" type="number" data-change="rule" data-field="difficultyMax" value="${App.num(r.difficultyMax)}" data-focus-id="dock-d">级</span>
       ${h.pop('a-rules', `<button type="button" class="drop-btn" data-action="pop" data-pop="%POP%">细则 ▾</button>`,
         `<div class="pop-title">选题细则</div><div class="rules">${h.ruleRows()}</div>`, 'up')}`

  return `<div class="va">
    <section class="panel va-table">
      <div class="va-toolbar">
        <input class="inp" data-input="search" data-focus-id="search" placeholder="检索姓名／学号" value="${esc(state.search)}">
        ${h.seg('classId', [['', '全部'], ['9班', '9班'], ['10班', '10班']])}
        ${h.pop('a-score', `<button type="button" class="drop-btn" data-action="pop" data-pop="%POP%">得分率：${App.scoreLabel()} ▾</button>`, h.scorePopHtml())}
        <label class="ck"><input type="checkbox" data-change="only-weak" ${state.onlyWeak ? 'checked' : ''}>只看有明显薄弱</label>
        <span style="flex:1"></span>
        ${h.pop('a-range', `<button type="button" class="drop-btn${state.range.size ? '' : ' warn'}" data-action="pop" data-pop="%POP%">训练范围：${App.rangeLabel()} ▾</button>`, rangePop, 'right range-pop')}
      </div>
      <div class="va-scroll" data-scroll-key="a-table">
        <table>
          <colgroup><col style="width:44px"><col style="width:110px"><col style="width:72px"><col style="width:110px"><col style="width:130px"><col style="width:84px"><col style="width:72px"><col><col style="width:64px"></colgroup>
          <thead><tr>
            <th><input type="checkbox" data-action="toggle-filtered" ${allSel ? 'checked' : ''}${someSel ? ' data-ind="1"' : ''}></th>
            <th class="sortable" data-action="sort-head" data-val="class">姓名</th>
            <th class="sortable" data-action="sort-head" data-val="class">班级${state.sort === 'class' ? ' <span class="arrow">▲</span>' : ''}</th>
            <th class="sortable num" data-action="sort-head" data-val="class">学号</th>
            <th class="r sortable" data-action="sort-head" data-val="score">考试得分率${sortMark('score')}</th>
            <th class="r sortable" data-action="sort-head" data-val="weak">明显薄弱${sortMark('weak')}</th>
            <th class="r">还不稳</th>
            <th>主要薄弱</th>
            <th>概况</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
      <div class="va-foot">筛出 ${list.length} 人 · 已选 ${n} 人 · 点击行勾选，按住 Shift 连续勾选</div>
    </section>
    <section class="panel va-dock"><div class="va-dock-grid">
      <div class="dock-sel">${n
        ? `<span class="l1"><b>已选 ${n} 人</b><button type="button" class="btn btn-ghost" data-action="clear-selected">清空</button></span><span class="names">${esc(names)}${n > 3 ? ' 等' : ''}</span>`
        : '<span class="l1"><b style="font-size:15px">未选学生</b></span><span class="names">在上方名单勾选</span>'}</div>
      <div class="dock-mid">
        <div class="row">${h.seg('purpose', [['training', '训练卷'], ['handout', '刷题讲义'], ['wrong_book', '错题本']])}${dockMid}</div>
        <span class="cap">${App.purposeNote()}</span>
      </div>
      <div class="dock-right">${dockCaption}${h.primary()}</div>
    </div></section>
  </div>`
}
