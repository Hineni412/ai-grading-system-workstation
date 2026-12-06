const searchParams = new URLSearchParams(location.search);
const variants = ['A', 'B', 'C'];
const state = {
  view: searchParams.get('page') === 'paper' ? 'paper' : 'tag',
  variant: variants.includes(searchParams.get('variant')) ? searchParams.get('variant') : 'A',
  classroom: '全部', chapterMulti: false, chapterOpen: new Set(),
  chapterSelected: new Set(chapters[0].sections.map(section => section.id)),
  paperMulti: false, paperCollapsed: new Set(), paperSelected: new Set(), activePaper: 'p1',
  keyword: '', category: '全部', onlyIssues: false, year: '', file: '', progress: '', page: 1,
};
const paperPageSize = 24;
const issueNames = { review: '判定点待审', pending: '基础未完成', unlinked: '无直接关键步骤', optional: '无直接关联 · 选填' };
const issueShort = { review: '待审', pending: '未完成', unlinked: '待关联', optional: '选填' };

function icon(name) {
  return `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}

function check(id, label, action, value, checked, mixed = false) {
  return `<label class="check-hit"><input id="${id}" type="checkbox" aria-label="${label}" data-action="${action}" value="${value}" ${checked ? 'checked' : ''} ${mixed ? 'data-mixed' : ''}></label>`;
}

function segments(items, active, action, label, extra = '') {
  return `<div class="segmented ${extra}" role="group" aria-label="${label}">${items.map((item, index) =>
    `<button id="${action}-${index}" type="button" data-action="${action}" data-value="${item}" aria-pressed="${item === active}">${item}</button>`).join('')}</div>`;
}

function mastery(node) {
  if (!node || node.rate === null) return null;
  const allClasses = state.classroom === '全部';
  let oddIndex = 0;
  const bands = allClasses ? node.bands : node.bands.map(n => {
    const half = Math.floor(n / 2);
    if (n % 2 === 0) return half;
    const extra = oddIndex % 2 === (state.classroom === '9班' ? 0 : 1);
    oddIndex += 1;
    return half + Number(extra);
  });
  return { bands, rate: node.rate + (allClasses ? 0 : state.classroom === '9班' ? 4 : -4), need: bands[0] + bands[1] };
}

function masteryMarkup(node, table = false) {
  const data = mastery(node);
  if (!data) return table ? '<span class="chapter-missing">暂无作答证据</span>' : '';
  const [weak, unsteady, stable, insufficient] = data.bands;
  const breakdown = `明显薄弱 ${weak} 人、还不稳 ${unsteady} 人、较稳定 ${stable} 人、证据不足 ${insufficient} 人`;
  return `<span class="chapter-stat" title="掌握度 ${data.rate}% · ${breakdown}">
    <span class="mastery-fragment"><b aria-label="掌握度 ${data.rate}%">${data.rate}%</b><span class="tier-bar" role="img" aria-label="${breakdown}">${data.bands.map((n, index) => `<i class="tier-${index}" style="flex-grow:${n}" ${n ? '' : 'hidden'}></i>`).join('')}</span></span>
    <span class="attention-fragment ${data.need ? 'has-need' : ''}" aria-label="需关注 ${data.need} 人">${table ? '' : '需关注 '}${data.need} 人</span>
  </span>`;
}

function chapterIds(node) {
  return node.sections?.map(section => section.id) ?? [node.id];
}

function selectedChapters() {
  return chapters.flatMap(chapter => chapter.sections.every(section => state.chapterSelected.has(section.id))
    ? [chapter] : chapter.sections.filter(section => state.chapterSelected.has(section.id)));
}

function chapterRow(node, isSection = false) {
  const compact = state.variant === 'B';
  const table = state.variant === 'C';
  const ids = chapterIds(node);
  const selected = ids.every(id => state.chapterSelected.has(id));
  const partial = !selected && ids.some(id => state.chapterSelected.has(id));
  const expanded = state.chapterOpen.has(node.id);
  const label = `${node.prefix} ${node.title}`;
  return `<div class="chapter-row ${selected ? 'is-current' : ''}">
    <div class="chapter-rail">${isSection ? '<span class="branch-spacer" aria-hidden="true"></span>' :
      `<button type="button" class="icon-button branch-toggle" id="branch-${node.id}" data-action="branch" data-value="${node.id}" aria-expanded="${expanded}" aria-label="${expanded ? '收起' : '展开'}${label}">${icon('right')}</button>`}
      ${!compact || state.chapterMulti ? check(`check-${node.id}`, `多选 ${label}`, 'chapter-check', node.id, selected, partial) : ''}</div>
    <button type="button" class="chapter-hit" id="chapter-${node.id}" data-action="chapter" data-value="${node.id}" aria-pressed="${selected}">
      <span class="chapter-name"><span class="chapter-prefix">${node.prefix}</span>${node.title}</span>
      <span class="chapter-count">${node.count} 题</span>${compact ? '' : masteryMarkup(node, table)}
    </button>
  </div>`;
}

function tagSidebar() {
  const compact = state.variant === 'B';
  const table = state.variant === 'C';
  const selected = selectedChapters();
  const selectedNode = selected.length === 1 ? selected[0] : null;
  return `<header class="side-head">
    <div class="side-title"><h2>章节</h2>
      <details id="scope-details" class="scope-details"><summary class="icon-button" aria-label="章节题数与学情说明" title="章节题数与学情说明">${icon('help')}</summary><div class="hint-box"><p>题数按主考小节计数。点章节名称可单选，勾选可多选。</p><p>百分比为掌握度，色条为四档人数。明显薄弱与还不稳计入需关注。</p><div class="legend"><span><i class="tier-0"></i>明显薄弱</span><span><i class="tier-1"></i>还不稳</span><span><i class="tier-2"></i>较稳定</span><span><i class="tier-3"></i>证据不足</span></div><p>另有 ${offVolume} 题的主考小节在本册以外。</p></div></details>
      ${compact ? `<button id="chapter-multi" class="plain-action side-total" type="button" data-action="chapter-multi" aria-pressed="${state.chapterMulti}">${icon('square-check')}多选</button>` : ''}
    </div>
    <p class="scope-note">本学期 6 场考试 + 已发布训练</p>
    <div class="class-line"><span>班级</span>${segments(['全部', '9班', '10班'], state.classroom, 'class', '班级')}</div>
  </header>
  <div class="chapter-lead">
    <button type="button" id="chapter-all" class="chapter-all" data-action="chapter-all" aria-pressed="${selected.length === 0}">${icon('list')}<span>全部章节</span><span class="chapter-count">${chapterTotal} 题</span></button>
    ${table ? '<div class="column-head chapter-columns"><span>章节 / 主考题数</span><span>掌握度</span><span>需关注</span></div>' : '<div class="column-head"><span class="column-end">主考题数</span></div>'}
  </div>
  <nav id="side-list" class="side-list chapter-list" aria-label="章节范围">${chapters.map(chapter => `<div class="chapter-group">${chapterRow(chapter)}${state.chapterOpen.has(chapter.id) ? `<div class="chapter-children">${chapter.sections.map(section => chapterRow(section, true)).join('')}</div>` : ''}</div>`).join('')}</nav>
  ${compact ? `<div class="selected-summary">${selectedNode
    ? `<strong>${selectedNode.prefix} ${selectedNode.title}</strong>${masteryMarkup(selectedNode) || '<p>暂无作答证据</p>'}`
    : `<strong>${selected.length ? `已选 ${selected.length} 个章节范围` : '全部章节'}</strong><p>点一个章节可查看该处学情。</p>`}</div>`
    : `<div class="side-footer quiet-footer">另有 ${offVolume} 题的主考小节在本册以外</div>`}`;
}

function paperNeedsWork(paper) {
  return Boolean(paper.issue && paper.issue !== 'optional');
}

function filteredPapers() {
  const keyword = state.keyword.trim().toLowerCase();
  return papers.filter(paper => (!keyword || `${paper.title} ${folders[paper.group]} ${paper.year} ${paper.kind}`.toLowerCase().includes(keyword))
    && (state.category === '全部' || paper.kind === state.category)
    && (!state.onlyIssues || paperNeedsWork(paper))
    && (!state.year || paper.year === state.year)
    && (!state.file || paper.file === state.file)
    && (!state.progress || (state.progress === 'complete' ? !paperNeedsWork(paper) : paper.issue === state.progress || (state.progress === 'unlinked' && paper.issue === 'optional'))));
}

function paperStatus(paper, short = false, includeComplete = false) {
  if (!paper.issue) return includeComplete ? '<span class="paper-status is-complete">基础完整</span>' : '';
  return `<span class="paper-status${paper.issue === 'optional' ? ' paper-tally' : ''}" title="${paper.issueCount} 题${issueNames[paper.issue]}">${short ? `${issueShort[paper.issue]} ${paper.issueCount}` : `${paper.issueCount} 题${issueNames[paper.issue]}`}</span>`;
}

function paperRow(paper) {
  const compact = state.variant === 'B';
  const table = state.variant === 'C';
  const current = state.activePaper === paper.id;
  const showCheck = !compact || state.paperMulti;
  const title = `<span class="paper-name">${paper.title}</span>`;
  return `<div class="paper-row ${current ? 'is-current' : ''} ${showCheck ? 'has-check' : ''}">
    ${showCheck ? check(`check-${paper.id}`, `选择 ${paper.title}`, 'paper-check', paper.id, state.paperSelected.has(paper.id)) : ''}
    <button type="button" class="paper-hit" id="paper-${paper.id}" data-action="paper" data-value="${paper.id}" aria-pressed="${current}">
      ${compact ? `${title}<span class="paper-tally paper-quick-count">${paperNeedsWork(paper) ? `<span title="${paper.issueCount} 题${issueNames[paper.issue]}">${icon('warning')}<span class="visually-hidden">${paper.issueCount} 题${issueNames[paper.issue]}</span></span>` : ''}${paper.count} 题</span>` : table
      ? `<span>${title}<span class="paper-meta">${paper.year} · ${paper.kind}</span></span><span class="paper-tally">${paper.count}</span>${paperStatus(paper, true) || '<span class="paper-tally" aria-label="基础完整">—</span>'}`
      : `${title}<span class="paper-meta"><span>${paper.year} · ${paper.kind} · ${paper.count} 题</span>${paperStatus(paper)}</span>`}
    </button>
    ${compact ? '' : `<button type="button" class="icon-button" id="menu-${paper.id}" data-action="paper-menu" data-value="${paper.id}" aria-haspopup="true" aria-label="更多操作：${paper.title}" title="更多操作">${icon('more')}</button>`}
  </div>`;
}

function selectFilter(id, label, items) {
  return `<label>${label}<select id="filter-${id}" data-action="extra-filter" data-value="${id}">${items.map(([value, name]) =>
    `<option value="${value}" ${state[id] === value ? 'selected' : ''}>${name}</option>`).join('')}</select></label>`;
}

function paperSidebar(matching, onPage) {
  const compact = state.variant === 'B';
  const table = state.variant === 'C';
  const selectedCount = state.paperSelected.size;
  const matchingSelected = matching.filter(paper => state.paperSelected.has(paper.id)).length;
  const pageCount = Math.ceil(matching.length / paperPageSize);
  const active = papers.find(paper => paper.id === state.activePaper);
  const extraCount = [state.year, state.file, state.progress].filter(Boolean).length;
  return `<header class="side-head paper-head">
    <div class="side-title"><h2>试卷目录</h2><span class="side-total" role="status">${matching.length} 份</span></div>
    <label class="search-box">${icon('search')}<input id="paper-search" type="search" aria-label="搜索试卷名称、地区或教材" placeholder="搜索试卷名称、地区或教材" autocomplete="off"></label>
    ${segments(['全部', '中考', '期中', '期末', '小测'], state.category, 'category', '试卷类型', 'kinds')}
    <div class="filter-line"><label class="line-check"><input id="issue-filter" type="checkbox" data-action="issue-filter" ${state.onlyIssues ? 'checked' : ''}>只看有问题</label>
      <details class="extra-filters" id="extra-filters"><summary class="plain-action">${icon('filter')}更多筛选${extraCount ? ` (${extraCount})` : ''}</summary><div class="filter-popover">
        ${selectFilter('year', '年份', [['', '全部年份'], ['2026', '2026'], ['2025', '2025']])}
        ${selectFilter('file', '文件', [['', '全部文件'], ['Word', 'Word'], ['PDF', 'PDF']])}
        ${selectFilter('progress', '进度', [['', '全部进度'], ['complete', '基础分析完整'], ['pending', '基础分析未完成'], ['review', '判定点待审'], ['unlinked', '关键步骤未直接关联（含中考选填）']])}
        <button class="plain-action" id="reset-filters" type="button" data-action="reset-filters">清除筛选</button>
      </div></details>
    </div>
  </header>
  <div class="bulk-bar">${compact && !state.paperMulti
    ? `<button class="plain-action" type="button" id="paper-multi" data-action="paper-multi">${icon('square-check')}批量选择${selectedCount ? ` · 已选 ${selectedCount} 份` : ''}</button>`
    : `<label class="line-check"><input type="checkbox" data-action="select-papers" id="select-papers" title="全选所有符合筛选条件的试卷，包含其他页" ${matchingSelected === matching.length && matching.length ? 'checked' : ''} ${matchingSelected && matchingSelected < matching.length ? 'data-mixed' : ''} ${matching.length ? '' : 'disabled'}>全选</label>
      <span class="${selectedCount ? 'is-selected' : ''}" role="status">${selectedCount ? `已选 ${selectedCount} 份` : '未选择'}</span><span class="spacer"></span>
      <button class="control" id="batch-menu" type="button" data-action="batch-menu" ${selectedCount ? '' : 'disabled'}>批量操作${icon('down')}</button>
      ${selectedCount || compact ? `<button class="icon-button" id="clear-papers" type="button" data-action="${selectedCount ? 'clear-papers' : 'paper-multi'}" aria-label="${selectedCount ? '取消选择' : '退出批量选择'}" title="${selectedCount ? '取消选择' : '退出批量选择'}">${icon('close')}</button>` : ''}`}</div>
  <div id="side-list" class="side-list paper-list" aria-label="试卷列表">${table && onPage.length ? '<div class="column-head paper-columns"><span>试卷</span><span>题数</span><span>问题</span></div>' : ''}
    ${onPage.length ? folders.map((folder, group) => {
      const subset = onPage.filter(paper => paper.group === group);
      if (!subset.length) return '';
      const groupPapers = matching.filter(paper => paper.group === group);
      const selected = groupPapers.filter(paper => state.paperSelected.has(paper.id)).length;
      const expanded = !state.paperCollapsed.has(group) || Boolean(state.keyword.trim());
      return `<section class="paper-group"><header class="folder-head">
        ${!compact || state.paperMulti ? check(`folder-check-${group}`, `全选 ${folder}`, 'folder-check', group, selected === groupPapers.length, selected > 0 && selected < groupPapers.length) : ''}
        <button type="button" class="folder-toggle" id="folder-${group}" data-action="folder" data-value="${group}" aria-expanded="${expanded}">${icon('right')}${icon('folder')}<strong>${folder}</strong><span>${groupPapers.length} 份</span></button></header>
        ${expanded ? subset.map(paperRow).join('') : ''}</section>`;
    }).join('') : '<p class="empty-list" role="status">当前筛选下没有试卷</p>'}</div>
  ${compact && active ? `<div class="selected-summary"><div class="summary-paper-line"><strong>${active.title}</strong>
    <div class="summary-paper-actions"><button type="button" id="edit-current" class="icon-button" data-action="preview-operation" data-value="edit" aria-label="编辑信息" title="编辑信息">${icon('edit')}</button><button type="button" id="delete-current" class="icon-button" data-action="preview-operation" data-value="delete" aria-label="删除试卷" title="删除试卷">${icon('trash')}</button></div></div>
    <span class="paper-meta">${active.year} · ${active.kind} · ${active.count} 题 ${paperStatus(active, false, true)}</span></div>` : ''}
  ${pageCount > 1 ? `<nav class="side-footer paper-pager" aria-label="试卷分页"><button type="button" id="prev-paper-page" class="control" data-action="paper-page" data-value="-1" ${state.page <= 1 ? 'disabled' : ''}>上一页</button><span role="status">第 ${state.page} / ${pageCount} 页</span><button type="button" id="next-paper-page" class="control" data-action="paper-page" data-value="1" ${state.page >= pageCount ? 'disabled' : ''}>下一页</button></nav>` : ''}`;
}
