// 独立原型。三种方案共用候选顺序、数学题和内存中的试卷篮。
const variants = ['A', 'B', 'C'];
const requested = location.hash.slice(1) || new URL(location.href).searchParams.get('variant');
let variant = variants.includes(requested) ? requested : 'A';
let current = 0;
let opened = true;
let origin = 0;
let side = 'answer';
const basket = new Set();
const list = document.querySelector('#list');
const inspector = document.querySelector('#inspector');
const dialog = document.querySelector('#compare');
const dialogShell = document.querySelector('#compare-shell');
const dock = document.querySelector('#controls').content.firstElementChild.cloneNode(true);

function addButton(i) {
  const added = basket.has(i);
  return '<button type="button" data-action="basket" data-q="' + i + '" class="btn ' +
    (added ? 'selected' : 'primary') + '" aria-pressed="' + added +
    '" aria-label="' + (added ? '移出' : '加入') + '候选 ' + (i + 1) + '">' +
    (added ? '✓ 已加入' : '＋ 加入') + '</button>';
}
function switchPage(i, selected, inCard) {
  return '<div class="tabs" role="group" aria-label="候选 ' + (i + 1) + ' 的预览内容">' +
    [['stem', inCard ? '题面' : '完整题面'], ['answer', '答案与解析']].map(([key, label]) =>
      '<button type="button" data-action="side" data-side="' + key + '" data-q="' + i +
      '" aria-pressed="' + (key === selected) + '">' + label + '</button>').join('') + '</div>';
}
function candidate(q, i) {
  const active = opened && current === i;
  const header = '<header class="card-head"><div class="card-identity"><h3>候选 ' + (i + 1) +
    '</h3><span class="meta">' + q.kind + ' · 难度 ' + q.difficulty + ' · ' + q.relation +
    '</span><span class="tag">' + q.match + '</span></div>' + addButton(i) + '</header>';
  let contents, read = '';
  if (variant === 'B') {
    const visible = active ? side : 'stem';
    contents = '<div class="book"><div class="book-tools">' + switchPage(i, visible, true) +
      '<small>第 ' + q.number + ' 题</small></div><div class="card-scroll" role="region" aria-label="候选 ' +
      (i + 1) + ' ' + (visible === 'stem' ? '题面' : '答案') + '" tabindex="0">' +
      (visible === 'answer' ? solution(q) : stem(q)) + '</div></div>';
  } else {
    contents = stem(q);
    const label = variant === 'C' ? '对照题面与答案' : (active ? '关闭预览' : '查看题面与答案');
    read = '<button type="button" class="btn link" data-action="read" data-q="' + i +
      '" aria-expanded="' + active + '">' + label + '</button>';
  }
  return '<article data-card="' + i + '" class="candidate' + (active ? ' is-current' : '') + '">' +
    header + contents + '<footer class="card-foot">' + read + '<span class="fit">' + q.fit + '</span></footer></article>';
}
function navButtons() {
  return '<div class="page-tools"><button type="button" class="page-btn" data-action="next" data-step="-1"' +
    (current === 0 ? ' disabled' : '') + '>‹ 上一题</button><span>' + (current + 1) + ' / ' + questions.length +
    '</span><button type="button" class="page-btn" data-action="next" data-step="1"' +
    (current === questions.length - 1 ? ' disabled' : '') + '>下一题 ›</button></div>';
}
function closeButton() {
  return '<button type="button" class="icon-btn" data-action="close" aria-label="关闭预览" title="关闭预览（Esc）">×</button>';
}
function identity(q) {
  return '候选 ' + (current + 1) + ' · ' + q.kind + ' · 难度 ' + q.difficulty;
}
function paintReader(q) {
  inspector.hidden = variant !== 'A';
  if (inspector.hidden) { inspector.innerHTML = ''; return; }
  if (!opened) {
    inspector.innerHTML = '<div class="reader-idle"><h2>尚未选择题目</h2><p>点候选题下方的“查看题面与答案”，在这里阅读。</p></div>';
    return;
  }
  inspector.innerHTML = '<header class="reader-heading"><div><h2>第 ' + q.number + ' 题</h2><p>' + identity(q) +
    '</p></div>' + closeButton() + '</header><div class="reader-tabs">' + switchPage(current, side, false) +
    '</div><div class="reading-scroll" tabindex="0" role="region" aria-label="单题正文">' +
    (side === 'answer' ? solution(q) : stem(q)) + '</div><footer class="reader-foot">' +
    navButtons() + addButton(current) + '</footer>';
}
function paintDialog(q) {
  if (variant !== 'C' || !opened) {
    if (dialog.open) dialog.close();
    dialogShell.innerHTML = '';
    return;
  }
  dialogShell.innerHTML = '<header class="dialog-head"><div><h2 id="compare-title">第 ' + q.number +
    ' 题 · 题面与答案对照</h2><p>' + identity(q) + '</p></div>' + closeButton() +
    '</header><div class="compare-grid"><section class="compare-page"><h3 class="column-head">原题题面</h3>' +
    '<div class="reading-scroll" role="region" aria-label="完整题面" tabindex="0">' +
    (q.figure ? figure(false) : '') + stem(q, false) +
    '</div></section><section class="compare-page"><h3 class="column-head">答案与解析</h3>' +
    '<div class="reading-scroll" role="region" aria-label="完整答案" tabindex="0">' +
    (q.figure ? figure(true) : '') + solution(q, false) +
    '</div></section></div><footer class="compare-foot">' + navButtons() +
    '<div class="page-tools"><span>' + q.fit + '</span>' + addButton(current) + '</div></footer>';
  if (!dialog.open) dialog.showModal();
}
function focusControl(container, selector) {
  container.querySelector(selector)?.focus({preventScroll: true});
}
function render() {
  document.body.dataset.variant = variant;
  const scroll = list.scrollTop;
  list.innerHTML = questions.map(candidate).join('');
  list.scrollTop = scroll;
  paintReader(questions[current]);
  paintDialog(questions[current]);
  const dockHost = document.getElementById(dialog.open ? 'dialog-dock' : 'dock-home');
  if (dock.parentElement !== dockHost) dockHost.append(dock);
  dock.querySelectorAll('[data-variant]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.variant === variant)));
  drawPlots();
}
function selectVariant(next) {
  if (next === variant) return;
  variant = next; side = 'answer'; opened = true; origin = current;
  const url = new URL(location.href);
  url.hash = ''; url.searchParams.set('variant', next);
  try { history.replaceState(null, '', url); }
  catch { location.hash = next; }
  render();
  if (variant === 'B') list.querySelector('[data-card="' + current + '"]').scrollIntoView({block:'nearest'});
  focusControl(dock, '[data-variant="' + variant + '"]');
}
function closePreview() {
  if (!opened) return;
  opened = false; side = 'stem'; render();
  const selector = variant === 'B' ? '[data-side="stem"][data-q="' + current + '"]' :
    '[data-action="read"][data-q="' + origin + '"]';
  focusControl(list, selector);
}
function updateBasket(i) {
  if (basket.has(i)) basket.delete(i); else basket.add(i);
  document.querySelector('#basket-count').textContent = String(basket.size);
  document.querySelectorAll('button[data-action="basket"][data-q="' + i + '"]').forEach(b => {
    const added = basket.has(i);
    b.className = 'btn ' + (added ? 'selected' : 'primary');
    b.textContent = added ? '✓ 已加入' : '＋ 加入';
    b.setAttribute('aria-pressed', String(added));
    b.setAttribute('aria-label', (added ? '移出' : '加入') + '候选 ' + (i + 1));
  });
}
function cycle(step) {
  selectVariant(variants[(variants.indexOf(variant) + step + variants.length) % variants.length]);
}
document.addEventListener('click', e => {
  const button = e.target.closest('button');
  if (!button || button.disabled) return;
  const action = button.dataset.action;
  const i = Number(button.dataset.q);
  if (button.dataset.variant) selectVariant(button.dataset.variant);
  else if (action === 'cycle') cycle(Number(button.dataset.step));
  else if (action === 'close') closePreview();
  else if (action === 'basket') updateBasket(i);
  else if (action === 'source') {
    const original = button.closest('.original-answer');
    const showSource = button.getAttribute('aria-pressed') === 'false';
    original.querySelector('.source-stem').hidden = !showSource;
    original.querySelector('h4').textContent = showSource ? '参考答案原文' : '参考解答';
    button.setAttribute('aria-pressed', String(showSource));
    button.textContent = showSource ? '只看解答' : '看含题面的原文';
  }
  else if (action === 'read') {
    if (variant === 'A' && opened && current === i) { origin = i; closePreview(); return; }
    origin = current = i; opened = true; side = 'answer'; render();
    focusControl(variant === 'C' ? dialogShell : inspector, '[data-action="close"]');
  } else if (action === 'side') {
    origin = current = i; opened = true; side = button.dataset.side; render();
    focusControl(variant === 'B' ? list : inspector, '[data-q="' + i + '"][data-side="' + side + '"]');
  } else if (action === 'next') {
    current += Number(button.dataset.step);
    render();
    const host = dialog.open ? dialogShell : inspector;
    const selector = '[data-action="next"][data-step="' + button.dataset.step + '"]:enabled';
    focusControl(host, host.querySelector(selector) ? selector : '[data-action="next"]:enabled');
    if (variant === 'A') list.querySelector('[data-card="' + current + '"]').scrollIntoView({block:'nearest'});
  }
});
dialog.addEventListener('cancel', e => { e.preventDefault(); closePreview(); });
document.addEventListener('keydown', e => {
  if (e.altKey || e.ctrlKey || e.metaKey || e.target.closest('input, textarea, [contenteditable="true"]')) return;
  if (e.key === 'Escape' && opened) { e.preventDefault(); closePreview(); }
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    e.preventDefault(); cycle(e.key === 'ArrowLeft' ? -1 : 1);
  }
});
window.addEventListener('resize', drawPlots);
render();
