function dialogHead(title, context = '') {
  return '<header class="dialog-head"><div><h2 id="overlay-title">' + title + '</h2>' + (context ? '<p>' + context + '</p>' : '') + '</div>' + button('close','','icon-only','x','aria-label="关闭窗口"') + '</header>';
}
function tabButton(action, label, selected) {
  return button(action, label, 'tab' + (selected ? ' active' : ''), '', 'aria-pressed="' + selected + '"');
}
function assignmentsView() {
  const p = papers[focal-1];
  const inList = state.modalFilter === state.disposition;
  const wait = state.disposition === 'pending' ? 1 : 0;
  const archive = state.disposition === 'archived' ? 1 : 0;
  const tabs = '<div class="tabs">' + tabButton('view:pending','待认领 ' + wait,state.modalFilter === 'pending') + tabButton('view:archived','已弃用 ' + archive,state.modalFilter === 'archived') + '</div>';
  const work = inList ? '<div class="modal-summary">' + paperIdentity(p) + (state.decision ? '' : paperActions(p)) + '</div><p class="modal-note">' + explanation(p) + '</p>' + decisionBox(p) + preview(p) + '<details class="scores"><summary>原批改结果 <b>36 / 100 分</b></summary><table><thead><tr><th>评分项</th><th>得分</th><th>评分依据</th></tr></thead><tbody><tr><td>第 1 题</td><td>9 / 25</td><td>展开式正确，未求出最终结果。</td></tr><tr><td>第 2 题</td><td>12 / 25</td><td>教师确认分，保留原判。</td></tr><tr><td>第 3 题</td><td>8 / 25</td><td>列出勾股关系。</td></tr><tr><td>第 4 题</td><td>7 / 25</td><td>列出一班的数量关系。</td></tr></tbody></table></details>' : '<div class="empty"><span>' + icon('inbox') + '</span><h3>' + (state.notice || (state.modalFilter === 'pending' ? '没有待认领答卷' : '没有已弃用答卷')) + '</h3>' + (archive ? button('view:archived','查看已弃用答卷','outline','archive') : wait ? button('view:pending','查看待认领答卷','outline') : '') + '</div>';
  const record = inList ? '<details class="scores"><summary>解除关联记录</summary><p>原关联学生为示例学生 19。教师已解除这份卷与该生的关联。</p></details>' : '';
  return dialogHead('答卷归属','八年级数学阶段练习') + tabs + '<div class="dialog-content assignment-content">' + work + record + '</div>';
}
function batchView() {
  const overview = state.bulkTab === 'overview';
  const tabs = '<div class="tabs">' + tabButton('batch-tab:overview','预检记录',overview) + tabButton('batch-tab:files','答卷文件 · 2',!overview) + '</div>';
  const facts = [
    ['首次姓名识别','本机识别，未调用 AI · 自动匹配 15 份，需确认 3 份'],
    ['当前匹配','已匹配 ' + filtered('matched').length + ' 份，对应 ' + filtered('matched').length + ' 名学生'],
    ['当前待处理','未决 ' + filtered('todo').length + ' 份'],
    ['已排除','无效 1 份，已弃用 ' + filtered('archived').length + ' 份'],
    ['缺考候选',(21-filtered('matched').length) + ' 人'],
    ['答卷图像','增强卷 · 姓名识别和 AI 批改沿用本批选择'],
    ['正反面','PDF 第 1 页为正面，正面在奇数页']
  ];
  const records = '<dl class="facts">' + facts.map(([k,v])=>'<div><dt>' + k + '</dt><dd>' + v + '</dd></div>').join('') + '</dl><div class="batch-actions">' + button('info:supplement','补批新匹配的答卷','outline') + '</div>';
  const files = '<div class="file-records">' + ['A','B'].map(f=>'<div>' + icon('file-text') + '<strong>演示扫描 ' + f + '.pdf</strong><span>18 页</span></div>').join('') + '</div><div class="batch-actions">' + button('info:append','新增答卷文件','outline') + button('info:replace','替换全部答卷','weak discard') + '</div>';
  const notices = {supplement:'正式系统从这里补批符合条件的新匹配答卷。原型到此结束。', append:'正式系统从这里选择新文件，再运行预检。原型到此结束。', replace:'正式系统先准备新批次，最后确认时会清除旧资料。原型到此结束。'};
  return dialogHead('批次详情','八年级数学阶段练习 · 扫描 18 份') + tabs + '<div class="dialog-content">' + (overview ? records : files) + (state.info ? '<p class="action-note" role="status">' + notices[state.info] + '</p>' : '') + '</div>';
}
function gradeView() {
  return dialogHead('批改','八年级数学阶段练习') + '<div class="dialog-content"><h3>有效可批改 ' + filtered('matched').length + ' 份</h3><p>进入此步骤仅查看批改安排。原型在此结束。</p></div>';
}
function switcher() {
  const a = state.layout === 'A';
  return '<span class="demo-indicator"><b></b>交互原型</span><div class="demo-layout">' + button('variant:prev','','','chevron-left','aria-label="上一个布局"') + '<strong>' + (a ? 'A 并排核对' : 'B 专注看卷') + '</strong>' + button('variant:next','','','chevron-right','aria-label="下一个布局"') + '</div>' + button('demo-screen',state.screen === 'results' ? '回预检页' : '试用成绩中心小窗口','','panel-top') + button('reset','','','list-restart','aria-label="重置演示" title="重置演示"');
}
