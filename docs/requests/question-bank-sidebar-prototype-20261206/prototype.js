const sidebar = document.getElementById('sidebar');
const results = document.getElementById('results');
const actionMenu = document.getElementById('action-menu');
const actionDialog = document.getElementById('action-dialog');
let menuTrigger = null;
let dialogTrigger = null;

const lineGraph = `<svg class="question-graph" viewBox="0 0 146 108" role="img" aria-label="直线与纵轴交于 (0, 4)，与横轴交于 (8, 0)">
  <path d="M8 83h126l-5-3m5 3-5 3M25 100V6l-3 5m3-5 3 5M12 23l124 72M21 31h8m86 48v8" fill="none" stroke="currentColor" stroke-width="1.1"/>
  <circle cx="25" cy="31" r="2" fill="currentColor"/><circle cx="115" cy="83" r="2" fill="currentColor"/>
  <g fill="currentColor" font-family="Georgia, serif" font-size="12"><text x="15" y="34">4</text><text x="112" y="99">8</text><text x="16" y="96">O</text><text x="136" y="79">x</text><text x="29" y="11">y</text></g></svg>`;

function questionCard(record, index, source) {
  const [stem, type, topic, difficulty, choices, answer, graph] = record;
  return `<article class="question-card"><header class="question-heading"><h3>第 ${index + 1} 题</h3>${source ? `<p>${source}</p>` : ''}</header>
    <p class="question-stem">${stem}</p>${graph ? lineGraph : ''}
    ${choices ? `<div class="options">${choices.split('|').map(choice => `<span>${choice}</span>`).join('')}</div>` : ''}
    <div class="question-tags"><span>${type}</span><span>难度 ${difficulty}</span><span class="question-topic">${topic}</span></div>
    <details class="question-details"><summary>${icon('down')}展开详情</summary><p>${answer}</p></details></article>`;
}

function tagResults() {
  const selected = selectedChapters();
  const first = selected[0] ?? chapters[0];
  const topicScope = selected.length > 1 ? `已选 ${selected.length} 个章节范围` : selected.length ? `${first.prefix} ${first.title}` : '全部章节';
  const count = selected.length ? selected.reduce((total, node) => total + node.count, 0) : chapterTotal + offVolume;
  const questionSet = questions[first.chapter ?? first.id];
  const preview = first.chapter ? [questionSet[(Number(first.id.split('-')[1]) - 1) % questionSet.length]] : questionSet;
  const dimensions = ['题型', '知识点', '能力', '思想', '方法', '模型', '特殊考法', '错因'];
  return `<div class="result-controls">
    <div class="dimension-tabs" aria-label="标签维度">${dimensions.map((name, index) => `<span class="${index === 0 ? 'current' : ''}">${name}</span>`).join('')}</div>
    <div class="topics"><span class="topic-scope">${topicScope}</span>${preview.map(question => `<span class="topic-chip">${question[2]}</span>`).join('')}</div>
    <div class="preview-tools"><span class="context-filter"><b>作答形式</b><small class="current">全部</small><small>选择</small><small>填空</small><small>解答</small></span>
      <span class="context-filter"><b>难度</b><small>1–10</small></span><span class="context-filter"><b>来源</b><small class="current">全部</small><small>期中</small><small>期末</small><small>阶段练习</small><small>中考真题</small></span>
      <span class="preview-count numbers">共 <b>${count}</b> 题</span></div>
  </div>
  <div class="result-scroll"><div class="question-stack">${preview.map((question, index) => questionCard(question, index, '八年级上册练习')).join('')}</div></div>`;
}

function paperResults(paper) {
  if (!paper) return '<p class="result-empty">当前范围没有试卷可预览。</p>';
  const records = paper.id === 'p1' ? [questions.c5[0], questions.c4[1], questions.c4[0]]
    : paper.title.includes('一次函数') ? questions.c4
    : paper.title.includes('勾股定理') ? questions.c1 : [questions.c2[0], questions.c3[1], questions.c5[0]];
  return `<header class="paper-preview-head"><h2>${paper.title}</h2><div class="paper-preview-meta">
    <span>${paper.year} · ${paper.kind}</span><span>${folders[paper.group]}</span><span>${paper.count} 题</span>${paperStatus(paper, false, true)}</div></header>
    <div class="question-numbers" aria-label="原卷题号"><span>题号</span>${Array.from({ length: paper.count }, (_, index) => `<mark>${index + 1}</mark>`).join('')}</div>
    <div class="result-scroll"><div class="question-stack">${records.map((question, index) => questionCard(question, index)).join('')}</div></div>`;
}

function render({ resetList = false, resetResults = false } = {}) {
  const focus = document.activeElement;
  const focusId = sidebar.contains(focus) ? focus.id : '';
  const caret = focusId === 'paper-search' ? [focus.selectionStart, focus.selectionEnd] : null;
  const listScroll = resetList ? 0 : document.getElementById('side-list')?.scrollTop ?? 0;
  const resultScroll = resetResults ? 0 : results.querySelector('.result-scroll')?.scrollTop ?? 0;
  const openDetails = [...sidebar.querySelectorAll('details[open]')].map(details => details.id);
  const paperView = state.view === 'paper';
  document.body.dataset.view = state.view;
  document.body.dataset.variant = state.variant;
  document.getElementById('title-meta').textContent = paperView ? '全部试卷' : '八年级上册';
  document.querySelectorAll('.app-tabs button').forEach(button => button.setAttribute('aria-pressed', button.dataset.view === state.view));
  document.querySelectorAll('.prototype-switch [data-variant]').forEach(button => button.setAttribute('aria-pressed', button.dataset.variant === state.variant));
  results.classList.toggle('paper-preview', paperView);
  if (paperView) {
    const matching = filteredPapers();
    const from = (state.page - 1) * paperPageSize;
    const onPage = matching.slice(from, from + paperPageSize);
    if (!onPage.some(paper => paper.id === state.activePaper)) state.activePaper = onPage[0]?.id ?? '';
    sidebar.innerHTML = paperSidebar(matching, onPage);
    document.getElementById('paper-search').value = state.keyword;
    results.innerHTML = paperResults(papers.find(paper => paper.id === state.activePaper));
  } else {
    sidebar.innerHTML = tagSidebar();
    results.innerHTML = tagResults();
  }
  sidebar.querySelectorAll('[data-mixed]').forEach(input => { input.indeterminate = true; });
  for (const id of openDetails) {
    const details = document.getElementById(id);
    if (details) details.open = true;
  }
  const list = document.getElementById('side-list');
  if (list) list.scrollTop = listScroll;
  const preview = results.querySelector('.result-scroll');
  if (preview) preview.scrollTop = resultScroll;
  const restoreFocus = document.getElementById(focusId);
  if (restoreFocus && !restoreFocus.disabled) {
    restoreFocus.focus({ preventScroll: true });
    if (caret) restoreFocus.setSelectionRange(...caret);
  } else if (focusId === 'next-paper-page' || focusId === 'prev-paper-page') {
    document.getElementById(focusId === 'next-paper-page' ? 'prev-paper-page' : 'next-paper-page')?.focus({ preventScroll: true });
  } else if (focusId === 'paper-multi') {
    document.getElementById('select-papers')?.focus({ preventScroll: true });
  } else if (focusId === 'clear-papers') {
    (document.getElementById('paper-multi') ?? document.getElementById('select-papers'))?.focus({ preventScroll: true });
  }
}

function toggle(set, value, on = !set.has(value)) {
  if (on) set.add(value);
  else set.delete(value);
}

function updateFilters() {
  state.page = 1;
  render({ resetList: true, resetResults: true });
}

function updateAddress() {
  const url = new URL(location.href);
  url.searchParams.set('variant', state.variant);
  url.searchParams.set('page', state.view);
  history.replaceState(null, '', url);
}

function switchVariant(variant) {
  if (state.variant === variant) return;
  state.variant = variant;
  updateAddress();
  render();
}

function cycleVariant(step) {
  const index = variants.indexOf(state.variant);
  switchVariant(variants[(index + step + variants.length) % variants.length]);
}

function showPaperMenu(trigger, paperId) {
  if (actionMenu.matches(':popover-open')) actionMenu.hidePopover();
  menuTrigger = trigger;
  const options = paperId
    ? [['edit', '编辑信息', 'edit'], ['delete', '删除试卷…', 'trash']]
    : [['fill', '补齐缺失分析', 'spark'], ['answer', '仅生成缺失答案', 'file'], ['delete', '删除所选试卷…', 'trash']];
  actionMenu.innerHTML = options.map(([action, label, symbol]) => `<button type="button" data-action="preview-operation" data-value="${action}" data-paper="${paperId ?? ''}" data-batch="${!paperId}" class="${action === 'delete' ? 'danger' : ''}">${icon(symbol)}${label}</button>`).join('');
  actionMenu.showPopover();
  const anchor = trigger.getBoundingClientRect();
  const menuBox = actionMenu.getBoundingClientRect();
  actionMenu.style.left = `${Math.max(8, Math.min(anchor.right - menuBox.width, innerWidth - menuBox.width - 8))}px`;
  actionMenu.style.top = `${anchor.bottom + menuBox.height + 12 < innerHeight ? anchor.bottom + 5 : Math.max(8, anchor.top - menuBox.height - 5)}px`;
  actionMenu.querySelector('button').focus();
}

function previewOperation(button) {
  const { value: operation, paper: paperId, batch } = button.dataset;
  const paper = papers.find(item => item.id === (paperId || state.activePaper));
  const labels = { edit: '编辑试卷资料', delete: '核对删除范围', fill: '补齐缺失分析', answer: '仅生成缺失答案' };
  dialogTrigger = actionMenu.contains(button) ? menuTrigger : button;
  if (actionMenu.matches(':popover-open')) actionMenu.hidePopover();
  const target = batch === 'true' ? `已选 ${state.paperSelected.size} 份示例试卷` : `「${paper.title}」`;
  document.getElementById('action-title').textContent = labels[operation];
  document.getElementById('action-copy').textContent = `操作预览 · ${target}`;
  actionDialog.showModal();
}

document.addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  const { view, variant, cycle, action, value } = button.dataset;
  if (view && view !== state.view) {
    state.view = view;
    updateAddress();
    render({ resetList: true, resetResults: true });
    return;
  }
  if (variant) return switchVariant(variant);
  if (cycle) return cycleVariant(Number(cycle));
  if (action === 'paper-menu' || action === 'batch-menu') return showPaperMenu(button, value);
  if (action === 'preview-operation') return previewOperation(button);
  if (action === 'category') {
    state.category = value;
    return updateFilters();
  }
  if (action === 'reset-filters') {
    Object.assign(state, { keyword: '', category: '全部', onlyIssues: false, year: '', file: '', progress: '' });
    return updateFilters();
  }
  if (action === 'chapter') {
    const node = chapterNodes.find(item => item.id === value);
    state.chapterSelected = new Set(chapterIds(node));
    state.chapterOpen.add(node.chapter ?? node.id);
  } else if (action === 'chapter-all') state.chapterSelected.clear();
  else if (action === 'branch') toggle(state.chapterOpen, value);
  else if (action === 'class') state.classroom = value;
  else if (action === 'chapter-multi') state.chapterMulti = !state.chapterMulti;
  else if (action === 'paper') state.activePaper = value;
  else if (action === 'folder') toggle(state.paperCollapsed, Number(value));
  else if (action === 'paper-multi') state.paperMulti = !state.paperMulti;
  else if (action === 'clear-papers') state.paperSelected.clear();
  else if (action === 'paper-page') state.page += Number(value);
  else return;
  render({ resetList: action === 'paper-page', resetResults: ['chapter', 'chapter-all', 'paper', 'paper-page'].includes(action) });
});

function updateSearch(event) {
  if (event.target.id !== 'paper-search' || event.isComposing || state.keyword === event.target.value) return;
  state.keyword = event.target.value;
  updateFilters();
}

sidebar.addEventListener('input', updateSearch);
sidebar.addEventListener('compositionend', updateSearch);

sidebar.addEventListener('change', event => {
  const input = event.target;
  const action = input.dataset.action;
  if (action === 'issue-filter') {
    state.onlyIssues = input.checked;
    return updateFilters();
  }
  if (action === 'extra-filter') {
    state[input.dataset.value] = input.value;
    return updateFilters();
  }
  if (action === 'chapter-check') {
    const node = chapterNodes.find(item => item.id === input.value);
    for (const id of chapterIds(node)) toggle(state.chapterSelected, id, input.checked);
    if (input.checked) state.chapterOpen.add(node.chapter ?? node.id);
  } else if (action === 'paper-check') toggle(state.paperSelected, input.value, input.checked);
  else if (action === 'select-papers' || action === 'folder-check') {
    for (const paper of filteredPapers()) {
      if (action === 'select-papers' || paper.group === Number(input.value)) toggle(state.paperSelected, paper.id, input.checked);
    }
  } else return;
  render({ resetResults: action === 'chapter-check' });
});

document.addEventListener('pointerdown', event => {
  for (const details of sidebar.querySelectorAll('details[open]')) {
    if (!details.contains(event.target)) details.open = false;
  }
});

document.addEventListener('keydown', event => {
  if (event.key === 'Escape') {
    const details = event.target.closest('details[open]');
    if (sidebar.contains(details)) {
      details.open = false;
      details.querySelector('summary').focus();
    }
  }
  if (!['ArrowLeft', 'ArrowRight'].includes(event.key) || event.altKey || event.ctrlKey || event.metaKey
    || actionDialog.open || actionMenu.matches(':popover-open') || event.target.closest('input, textarea, select, [contenteditable]')) return;
  event.preventDefault();
  cycleVariant(event.key === 'ArrowLeft' ? -1 : 1);
});

actionDialog.addEventListener('close', () => dialogTrigger?.focus());
render();
