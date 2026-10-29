// 版式 C：学生 × 小节 矩阵
App.VARIANTS.C.render = () => {
  const { state, esc, pct, h } = App
  const P = window.PROTO
  const list = App.visible()
  const n = state.selected.size
  const filtered = App.filtered()
  const inRange = App.rangeSections()
  const learned = P.chapters.filter(c => c.learned)
  const unlearned = P.chapters.filter(c => !c.learned)
  const cols = [...learned, ...(state.unlearnedOpen ? unlearned : [])]
    .flatMap(c => c.sections.map(s => ({ s, c })))
  const learnedSecs = learned.flatMap(c => c.sections)
  const unlearnedSecs = unlearned.flatMap(c => c.sections)
  const colgroup = '<colgroup>'
    + '<col style="width:36px"><col style="width:150px"><col style="width:84px"><col style="width:48px">'
    + learnedSecs.map(() => (state.unlearnedOpen ? '<col style="width:44px">' : '<col>')).join('')
    + (state.unlearnedOpen ? unlearnedSecs.map(() => '<col style="width:44px">').join('') + '<col style="width:24px">' : '<col style="width:88px">')
    + '</colgroup>'
  const tableMinW = 318 + learnedSecs.length * 44 + (state.unlearnedOpen ? unlearnedSecs.length * 44 + 24 : 88)

  const mark = v => (v === 'score' && state.sort === 'scoreAsc') ? ' <span class="arrow">▲</span>'
    : (v === 'score' && state.sort === 'scoreDesc') ? ' <span class="arrow">▼</span>'
    : (v === 'weak' && state.sort === 'weak') ? ' <span class="arrow">▼</span>' : ''
  const allSel = list.length && list.every(s => state.selected.has(s.id))
  const someSel = !allSel && list.some(s => state.selected.has(s.id))

  const head1 = [
    `<th class="stick corner" style="left:0" colspan="4"><input type="checkbox" data-action="toggle-filtered" ${allSel ? 'checked' : ''}${someSel ? ' data-ind="1"' : ''}> 学生（筛出 ${list.length}）</th>`,
    ...learned.map(c => {
      const st = App.chapterChecked(c)
      return `<th class="vc-ch${st === 'yes' ? ' in-range' : ''}" colspan="${c.sections.length}" title="${esc(c.label)}">
        <input type="checkbox" data-action="ch" data-id="${c.id}" ${st === 'yes' ? 'checked' : ''}${st === 'partial' ? ' data-ind="1"' : ''}>
        <span class="chlabel">${esc(c.label)}</span></th>`
    }),
    state.unlearnedOpen
      ? unlearned.map(c => {
          const st = App.chapterChecked(c)
          return `<th class="vc-ch is-unlearned${st === 'yes' ? ' in-range' : ''}" colspan="${c.sections.length}" title="${esc(c.label)}（未学）">
            <input type="checkbox" data-action="ch" data-id="${c.id}" ${st === 'yes' ? 'checked' : ''}${st === 'partial' ? ' data-ind="1"' : ''}>
            <span class="chlabel">${esc(c.label)}</span></th>`
        }).join('') + `<th class="vc-ch is-unlearned" data-action="unlearned" title="收起">◂</th>`
      : `<th class="vc-ch is-unlearned" data-action="unlearned" title="展开未学章节">未学 ${unlearned.length} 章 ▸</th>`,
  ].join('')

  const head2 = [
    '<th class="stick" style="left:0;width:36px"></th>',
    '<th class="stick" style="left:36px;width:150px">姓名</th>',
    `<th class="stick sortable" style="left:186px;width:84px" data-action="sort-head" data-val="score">得分率${mark('score')}</th>`,
    `<th class="stick sortable" style="left:270px;width:48px" data-action="sort-head" data-val="weak">薄弱${mark('weak')}</th>`,
    ...cols.map(({ s, c }) => {
      const weakN = filtered.filter(st => App.sectionTier(st, s) === 'weak').length
      return `<th class="vc-sec${inRange.has(s.id) ? '' : ' dim'}${c.learned ? '' : ' is-unlearned'}" title="${s.code} ${esc(s.label)}${c.learned ? '' : '（未学）'}">
        <input type="checkbox" data-action="sec" data-id="${s.id}" ${inRange.has(s.id) ? 'checked' : ''}>
        <span class="scode">${s.code}</span>
        ${weakN ? `<button type="button" class="vc-weakpick" data-action="sec-weak-pick" data-id="${s.id}" title="勾选本节明显薄弱的 ${weakN} 人">${weakN}</button>` : '<span class="vc-weakpick" style="color:var(--muted)">–</span>'}</th>`
    }),
    '<th class="vc-sec dim"></th>',
  ].join('')

  const body = list.map(s => {
    const w = App.weakCount(s)
    const cells = cols.map(({ s: sec, c }) => {
      const tier = App.sectionTier(s, sec)
      const dim = inRange.has(sec.id) ? '' : ' dim'
      const weakTypes = (sec.typeIds || []).filter(tid => ['weak', 'unsteady'].includes(s.tiers[tid]))
        .map(tid => P.types.find(t => t.id === tid).name)
      const tip = `${s.name} · ${sec.code} ${sec.label}：${tier ? App.tierText[tier] : '无作答'}${weakTypes.length ? `（${weakTypes.slice(0, 3).join('、')}${weakTypes.length > 3 ? '…' : ''}）` : ''}`
      return `<td class="vc-cell${dim}" title="${esc(tip)}"><i class="tierbox ${tier || 'none'}"></i></td>`
    }).join('')
    return `<tr data-action="toggle-student" data-id="${s.id}" class="${state.selected.has(s.id) ? 'is-sel' : ''}">
      <td class="stick" style="left:0"><input type="checkbox" ${state.selected.has(s.id) ? 'checked' : ''} tabindex="-1"></td>
      <td class="stick" style="left:36px"><span class="vc-name">${esc(s.name)} <span class="muted">${s.cls}</span>
        <button type="button" class="icon-btn" data-action="drawer" data-id="${s.id}" title="概况">ⓘ</button></span></td>
      <td class="stick" style="left:186px">${h.scorePill(s)}</td>
      <td class="stick" style="left:270px">${w ? `<span class="weak-n">${w}</span>` : '<span class="muted">–</span>'}</td>
      ${cells}<td class="vc-cell dim"></td></tr>`
  }).join('')

  const r = state.rules[state.purpose]
  return `<div class="vc">
    <section class="panel vc-matrix">
      <div class="vc-toolbar">
        <input class="inp" data-input="search" data-focus-id="search" placeholder="检索姓名／学号" value="${esc(state.search)}">
        ${h.seg('classId', [['', '全部'], ['9班', '9班'], ['10班', '10班']])}
        ${h.pop('c-score', `<button type="button" class="drop-btn" data-action="pop" data-pop="%POP%">得分率：${App.scoreLabel()} ▾</button>`, h.scorePopHtml())}
        <label class="ck"><input type="checkbox" data-change="only-weak" ${state.onlyWeak ? 'checked' : ''}>只看有明显薄弱</label>
        <span style="flex:1"></span>
        ${h.legend()}
      </div>
      <div class="vc-scroll" data-scroll-key="c-scroll">
        <table style="min-width:${tableMinW}px">
          ${colgroup}
          <thead><tr>${head1}</tr><tr>${head2}</tr></thead>
          <tbody>${body}</tbody>
        </table>
      </div>
      <div class="vc-foot">筛出 ${list.length} 人 · 已选 ${n} 人
        <button type="button" class="btn btn-ghost" data-action="toggle-filtered">${allSel ? '取消勾选这 ' : '勾选这 '}${list.length} 人</button>
        <button type="button" class="btn btn-ghost" data-action="clear-selected" ${n ? '' : 'disabled'}>清空</button>
        · 勾选列头可把该节放入训练范围</div>
    </section>
    <aside class="panel vc-side" data-scroll-key="c-side">
      <h3>${n ? `给 ${n} 名学生出` : '出卷设置'}</h3>
      <div class="blk"><strong>训练范围</strong>
        <p class="cap" style="margin:4px 0 8px">${App.rangeSummaryText()}</p>
        <button type="button" class="btn" data-action="range-learned">全选已学</button>
        <button type="button" class="btn" data-action="range-clear">清空</button></div>
      <div class="blk">
        ${h.seg('purpose', [['training', '训练卷'], ['handout', '刷题讲义'], ['wrong_book', '错题本']], 'seg-full')}
        <p class="note">${App.purposeNote()}</p>
        ${state.purpose === 'wrong_book' ? h.wrongBookBlock() : `
          ${h.seg('mode', [['individual', '一人一卷'], ['shared', '多人同卷']], 'seg-full')}
          <div class="grid2">
            <label>${App.countLabel()}<input class="inp inp-num" type="number" data-change="rule" data-field="questionCount" value="${App.num(r.questionCount)}" data-focus-id="c-q"><small>${App.countCap()}</small></label>
            <label>难度上限<input class="inp inp-num" type="number" data-change="rule" data-field="difficultyMax" value="${App.num(r.difficultyMax)}" data-focus-id="c-d"><small>1–10 级</small></label>
          </div>
          <details class="rules"><summary>选题细则</summary>${h.ruleRows()}</details>`}
      </div>
      <div class="blk">${h.blockedCaption()}<div style="height:8px"></div>${h.primary('wfull')}</div>
    </aside>
  </div>`
}
