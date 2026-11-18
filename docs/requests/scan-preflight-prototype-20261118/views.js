function renderRail() {
  const scan = state.screen === 'preflight';
  function link(action, label, symbol, active) {
    return button(action, '', 'rail-link' + (active ? ' current' : ''), symbol, 'title="' + label + '" aria-label="' + label + '"' + (active ? ' aria-current="page"' : ''));
  }
  const still = (key) => '<span class="rail-still" aria-hidden="true">' + icon(key) + '</span>';
  return '<img class="brand" src="../../../frontend/src/assets/brand-mark.svg" alt="阅卷系统"><div class="rail-group">' + still('clipboard-list') + still('search') + still('file-text') +
    link('screen:preflight','考试批改','circle-check',scan) + link('screen:results','成绩中心','chart-no-axes-column-increasing',!scan) + still('book-open') + still('layers') + '</div><div class="rail-end">' + still('settings-2') + '</div>';
}
function renderHeader() {
  const scan = state.screen === 'preflight';
  const steps = '<div class="steps" aria-label="阅卷流程"><b><i></i>答卷与预检</b><em></em><span>' + icon('circle-check') + '批改</span><em></em><span>' + icon('circle-check') + '复核</span></div>';
  const active = state.disposition === 'pending';
  let resultButton = '';
  if (state.disposition !== 'matched') resultButton = button('assignments', (active ? '待认领答卷' : '已弃用答卷') + ' · 1 份', 'outline', active ? 'file-stack' : 'archive');
  return '<div class="header-title"><h1>' + (scan ? '考试批改' : '成绩中心') + '</h1><span>八年级数学阶段练习</span></div>' + (scan ? steps : resultButton);
}
function countsLine() {
  const ready = filtered('matched').length;
  return '<div class="counts"><span>扫描 <b>18</b> 份</span><i></i><span>可批改 <b>' + ready + '</b> 份</span><i></i><span class="' + (filtered('todo').length ? 'amber-text' : '') + '">需处理 <b>' + filtered('todo').length + '</b> 份</span></div>';
}
function queueSelect() {
  const opts = [['todo','需处理'],['auto','自动匹配'],['done','已处理'],['all','全部']];
  if (state.disposition === 'archived') opts.push(['archived','已弃用']);
  return '<select aria-label="筛选答卷" data-change="filter">' + opts.map(([key,label])=>'<option value="' + key + '"' + (state.filter === key ? ' selected' : '') + '>' + label + ' · ' + filtered(key).length + ' 份</option>').join('') + '</select>';
}
function listRow(p) {
  const selected = p.id === state.selected;
  return '<button class="queue-row' + (selected ? ' selected' : '') + '" data-do="paper:' + p.id + '" aria-pressed="' + selected + '"><span class="thumb">' + icon('file-text') + '</span><span><strong>' + (assignedName(p) || '答卷 ' + p.number) + '</strong><small>' + p.file.replace('.pdf','') + ' · ' + p.pages + '</small></span></button>';
}
function queuePanel(compact) {
  const rows = filtered(state.filter);
  if (compact) return '<div class="focus-queue">' + queueSelect() + (rows.length > 1 ? '<select aria-label="选择答卷" data-change="paper">' + rows.map(p=>'<option value="' + p.id + '"' + (p.id === state.selected ? ' selected' : '') + '>答卷 ' + p.number + '</option>').join('') + '</select>' : '') + '</div>';
  return '<aside class="queue panel"><div class="queue-head"><h3>' + icon('rows-3') + '答卷列表</h3>' + queueSelect() + '</div><div class="queue-body">' + (rows.map(listRow).join('') || '<p class="quiet no-rows">此筛选下没有答卷</p>') + '</div></aside>';
}
function docControls(p) {
  if (p.id !== focal || state.disposition === 'matched') return '<span class="quiet">' + (statusOf(p.id) === 'invalid' ? '已在预检中标记无效。' : '已归属 ' + assignedName(p) + '。') + '</span>';
  if (state.disposition === 'archived') return button('restore','恢复为待认领','outline','archive-restore');
  return button('claim','认领答卷','outline','user-round-check') + button('discard','弃用答卷','weak discard','archive');
}
function decisionBox(p) {
  if (p.id !== focal || !state.decision) return '';
  if (state.decision === 'discard') return '<section class="decision-box"><strong>弃用答卷 ' + p.number + '？</strong><p>这份卷将移出待认领列表。原卷、逐题批改和教师确认分都会保留，仍不计入任何学生的成绩或学情。</p><div>' + button('cancel','取消','outline') + button('confirm-discard','确认弃用','danger') + '</div></section>';
  return '<section class="decision-box claim-box"><label for="student">认领学生</label><div><select id="student" data-change="student"><option value="">选择已核对的学生</option>' + students.map((s,i)=>'<option value="' + s + '"' + (state.student === s ? ' selected' : '') + '>' + s + ' · 八年级 · 学号 08' + (17+i) + '</option>').join('') + '<option disabled>示例学生 01 · 已有成绩</option></select>' + button('confirm-claim','确认认领','primary','',state.student ? '' : 'disabled') + button('cancel','取消','weak') + '</div><p>沿用原批改和教师确认分，不重新调用模型。</p></section>';
}
function paperIdentity(p) {
  return '<div class="identity"><div><h3>答卷 <span>' + p.number + '</span></h3>' + statusTag(statusOf(p.id)) + '</div><p>' + p.file + ' <span>·</span> ' + p.pages + '</p></div>';
}
function explanation(p) {
  if (p.id !== focal) return '';
  if (state.disposition === 'pending') return '已解除错误关联，尚未计入学生成绩或学情。';
  if (state.disposition === 'archived') return '原卷和原批改已保留，可恢复为待认领。';
  return '原批改和教师确认分已归入该生名下。';
}
function paperActions(p) {
  return '<div class="decision-actions">' + docControls(p) + '</div>';
}
function preview(p) {
  const face = (key,label) => button('side:' + key,label,state.side === key ? 'on' : '','','aria-pressed="' + (state.side === key) + '"');
  return '<div class="preview"><div class="preview-head"><span class="viewer-label">' + icon('file-text') + '原卷预览</span><div class="preview-controls"><div class="seg">' + face('front','正面') + face('back','反面') + '</div>' + button('reader','', 'icon-only','maximize-2','aria-label="查看完整原卷" title="查看完整原卷"') + '</div></div><div class="desk">' + sampleSheet(p) + '</div></div>';
}
function emptyView() {
  const archived = state.disposition === 'archived';
  const link = archived ? button('show-archived','查看已弃用答卷','outline','archive') : '';
  return '<div class="empty"><span>' + icon('inbox') + '</span><h3>' + (state.notice || (state.filter === 'auto' ? '当前没有自动匹配待核对的答卷' : '当前没有需处理的答卷')) + '</h3><p>' + (archived ? '可在“已弃用”中查看原卷，或恢复为待认领。' : '可切换筛选查看其他答卷。') + '</p>' + link + '</div>';
}
function workArea() {
  const p = chosen();
  const focus = state.layout === 'B';
  if (focus) {
    const side = '<aside class="focus-side panel"><h3 class="queue-label">' + icon('rows-3') + '答卷核对</h3>' + queuePanel(true) + (p ? paperIdentity(p) + '<p class="desc">' + explanation(p) + '</p>' + (state.decision ? decisionBox(p) : paperActions(p)) : '') + '</aside>';
    return '<div class="workspace focus-mode"><div class="panel document">' + (p ? preview(p) : emptyView()) + '</div>' + side + '</div>';
  }
  const detail = p ? '<div class="doc-intro"><div>' + paperIdentity(p) + '<p class="desc">' + explanation(p) + '</p></div>' + (state.decision ? '' : paperActions(p)) + '</div>' + decisionBox(p) + preview(p) : emptyView();
  return '<div class="workspace">' + queuePanel(false) + '<section class="panel document">' + detail + '</section></div>';
}
function preflightPage() {
  return '<div class="stage-head"><div><h2>答卷与预检</h2>' + countsLine() + '</div><div class="row">' + button('batch','批次详情','outline','folder-open') + button('grade','进入批改 ' + icon('arrow-right'),'primary') + '</div></div>' + workArea();
}
function resultsPage() {
  const matched = filtered('matched');
  return '<div class="stage-head"><div><h2>成绩明细</h2><p class="desc">本场已归属 ' + matched.length + ' 份答卷</p></div></div><div class="panel results-table"><table><thead><tr><th>学生</th><th>答卷</th><th>状态</th></tr></thead><tbody>' + matched.map(p=>'<tr><td>' + assignedName(p) + '</td><td>' + p.number + '</td><td>已归属</td></tr>').join('') + '</tbody></table></div>';
}
