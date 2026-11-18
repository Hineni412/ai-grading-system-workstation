const byId = id => document.getElementById(id);
const overlay = byId('overlay');
const reader = byId('reader');
let dialogTrigger = '';

function render() {
  byId('rail').innerHTML = renderRail();
  byId('header').innerHTML = renderHeader();
  byId('main').innerHTML = state.screen === 'preflight' ? preflightPage() : resultsPage();
  byId('switcher').innerHTML = switcher();
  if (!state.modal) {
    if (overlay.open) overlay.close();
    return;
  }
  overlay.className = state.modal === 'assignments' ? 'wide-dialog' : '';
  overlay.innerHTML = state.modal === 'batch' ? batchView() : state.modal === 'grade' ? gradeView() : assignmentsView();
  if (!overlay.open) overlay.showModal();
}
function focusAction(action) {
  const scope = overlay.open ? overlay : document;
  const element = Array.from(scope.querySelectorAll('[data-do]')).find(el => el.dataset.do === action);
  element?.focus({preventScroll:true});
}
function focusAfter(action) {
  render();
  focusAction(action);
}
function clearChoice() {
  state.decision = '';
  state.student = '';
  state.info = '';
}
function selectFilter(key) {
  state.filter = key;
  state.selected = filtered(key)[0]?.id ?? null;
  state.side = 'front';
}
function openAssignments(trigger) {
  clearChoice();
  dialogTrigger = trigger;
  state.modal = 'assignments';
  state.modalFilter = state.disposition === 'archived' ? 'archived' : 'pending';
  state.side = 'front';
  state.notice = '';
}
function finishDecision(next) {
  state.disposition = next;
  const p = papers[focal-1];
  state.notice = next === 'archived' ? '答卷 ' + p.number + ' 已弃用' : next === 'matched' ? '答卷 ' + p.number + ' 已由' + state.owner + '认领' : '答卷 ' + p.number + ' 已恢复为待认领';
  byId('announce').textContent = state.notice;
  clearChoice();
  if (state.modal === 'assignments') {
    state.modalFilter = 'pending';
  }
  selectFilter('todo');
  focusAfter(next === 'archived' ? (overlay.open ? 'view:archived' : 'show-archived') : next === 'matched' ? (overlay.open ? 'close' : 'grade') : 'claim');
}
function closeOverlay() {
  state.modal = '';
  clearChoice();
  focusAfter(state.screen === 'results' && dialogTrigger === 'demo-screen' ? 'assignments' : dialogTrigger);
  if (document.activeElement === document.body) focusAction('demo-screen');
}
function changeLayout() {
  if (overlay.open || reader.open) return;
  state.layout = state.layout === 'A' ? 'B' : 'A';
  clearChoice();
  const address = new URL(location.href);
  address.searchParams.set('variant',state.layout);
  history.replaceState(null,'',address);
  render();
}
function activate(action) {
  const [key,value] = action.split(':');
  if (key === 'variant') { changeLayout(); focusAction(action); return; }
  if (key === 'reset') {
    Object.assign(state,{screen:'preflight', modal:'', disposition:'pending', owner:'', notice:''});
    selectFilter('todo'); clearChoice(); focusAfter('reset'); return;
  }
  if (key === 'screen' || key === 'demo-screen') {
    state.screen = key === 'screen' ? value : state.screen === 'results' ? 'preflight' : 'results';
    state.modal = ''; state.notice = ''; clearChoice();
    if (key === 'demo-screen' && state.screen === 'results') openAssignments(key);
    else if (state.screen === 'preflight') selectFilter('todo');
    render(); if (!overlay.open) focusAction(action); return;
  }
  if (key === 'reader') {
    const p = state.modal === 'assignments' ? papers[focal-1] : chosen();
    reader.innerHTML = '<div class="reader-head"><strong>答卷 ' + p.number + ' · ' + (state.side === 'front' ? '正面' : '反面') + '</strong>' + button('exit-reader','关闭','outline','x') + '</div><div class="reader-desk">' + sampleSheet(p) + '</div>';
    reader.showModal(); return;
  }
  if (key === 'exit-reader') { reader.close(); focusAction('reader'); return; }
  if (key === 'batch' || key === 'grade') {
    dialogTrigger = action;
    state.modal = key; state.info = ''; state.bulkTab = 'overview'; render(); return;
  }
  if (key === 'assignments') { openAssignments(action); render(); return; }
  if (key === 'close') { closeOverlay(); return; }
  if (key === 'batch-tab') { state.bulkTab = value; state.info = ''; }
  if (key === 'info') state.info = value;
  if (key === 'view') { clearChoice(); state.modalFilter = value; state.side = 'front'; state.notice = ''; }
  if (key === 'show-archived') { clearChoice(); selectFilter('archived'); state.notice = ''; focusAfter('restore'); return; }
  if (key === 'paper') { clearChoice(); state.selected = Number(value); state.side = 'front'; state.notice = ''; }
  if (key === 'side') state.side = value;
  if (key === 'claim' || key === 'discard') {
    state.decision = key; state.student = ''; render();
    if (key === 'discard') focusAction('cancel');
    else document.querySelector('#student')?.focus();
    return;
  }
  if (key === 'cancel') {
    const buttonKey = state.decision;
    clearChoice(); focusAfter(buttonKey); return;
  }
  if (key === 'confirm-discard' && state.disposition === 'pending') { finishDecision('archived'); return; }
  if (key === 'restore' && state.disposition === 'archived') { finishDecision('pending'); return; }
  if (key === 'confirm-claim' && state.disposition === 'pending' && students.includes(state.student)) {
    state.owner = state.student; finishDecision('matched'); return;
  }
  focusAfter(action);
}
document.addEventListener('click',event=>{
  const button = event.target.closest('button[data-do]');
  if (button) activate(button.dataset.do);
});
document.addEventListener('change',event=>{
  const select = event.target;
  const key = select.dataset.change;
  if (!key) return;
  if (key === 'filter') { clearChoice(); selectFilter(select.value); state.notice = ''; }
  if (key === 'paper') { clearChoice(); state.selected = Number(select.value); state.side = 'front'; }
  if (key === 'student') {
    state.student = select.value;
    (overlay.open ? overlay : document).querySelector('[data-do="confirm-claim"]').disabled = !state.student;
    return;
  }
  render();
  document.querySelector('[data-change="' + key + '"]')?.focus({preventScroll:true});
});
overlay.addEventListener('cancel',event=>{event.preventDefault(); if (state.decision) activate('cancel'); else closeOverlay();});
reader.addEventListener('cancel',event=>{event.preventDefault(); activate('exit-reader');});
document.addEventListener('keydown',event=>{
  if (event.key === 'Escape' && state.decision && !overlay.open && !reader.open) { activate('cancel'); return; }
  if (!['ArrowLeft','ArrowRight'].includes(event.key) || event.target.closest('select,input,textarea,[contenteditable]') || state.decision || overlay.open || reader.open) return;
  event.preventDefault(); changeLayout(); focusAction(event.key === 'ArrowLeft' ? 'variant:prev' : 'variant:next');
});
render();
