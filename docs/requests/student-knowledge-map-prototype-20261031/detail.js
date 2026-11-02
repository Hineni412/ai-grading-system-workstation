KG.nextText = node => ({
  weak: '核对作答后，安排同题型的针对练习。',
  unsteady: '结合作答中的失分，继续观察同类题表现。',
  stable: '需要复习时，可选讲义用途的巩固题。',
  insufficient: '先核对单次作答，再决定是否针对练习。',
  none: '无证据不等于不会；已教学时可安排新练习。'
}[node.tier]);
KG.trainLabel = node => node.tier === 'none' ? '安排新练习' : node.tier === 'stable' ? '进入巩固讲义' : '带入出训练';
KG.evidenceRow = row => `<button class="evidence-row ${row.accepted ? '' : 'pending'}" data-action="evidence" data-ref="${row.id}"><span class="evidence-title">${row.exam} · ${row.q}</span><span class="evidence-score ${row.score === 0 ? 'lost' : ''}">${row.score === null ? '待核对' : `${row.score} / ${row.fullScore} 分`}</span><small>${row.accepted ? `作答：${KG.escape(row.work)} · 已确认` : '未纳入本节点判断；不按零分处理'}</small></button>`;
KG.detailSections = function (state, node) {
  if (node.tier === 'none') return `<div class="detail-section"><h4>当前还不能判断</h4><p>这个题型尚无该学生的有效作答证据。</p><p class="hint">无证据不等于不会，也不能据此判断是否已经教学。</p></div><div class="detail-section"><h4>作答依据</h4><div class="detail-empty">暂无作答记录。可以切换其他题型查看已保存的依据。</div></div>`;
  const rows = KG.evidenceFor(node), shown = rows.slice(-3), source = KG.sampleFor(node);
  return `<div class="observation-line"><span>观测 <strong>${node.observations}</strong> 处</span><span>全对 <strong>${node.full}</strong> 处</span><span>${node.observations} 场考试</span></div><div class="detail-section"><h4>${node.tier === 'stable' ? '已有表现' : node.tier === 'insufficient' ? '这次作答中的疑点' : '失分主要表现'}</h4><p>${node.tier === 'stable' ? '已有作答均达成要求，继续结合后续表现观察。' : KG.escape(source[3])}</p>${node.tier === 'insufficient' ? '<p class="hint">目前只有 1 处观测，尚不能说明反复卡在这里。</p>' : ''}</div><div class="detail-section"><h4>作答依据 <span class="mini-count">最近 ${shown.length} 条 / 共 ${rows.length} 条</span></h4>${shown.map(KG.evidenceRow).join('')}${node.id === 'r2' ? KG.evidenceRow(KG.pendingEvidence(node)) : ''}<button class="text-button" data-action="node-evidence">查看全部作答依据 ${KG.icon('external', 14)}</button></div><div class="detail-section"><details><summary class="range-heading">掌握估计范围 <span>${node.low}%–${node.high}%</span></summary><div class="interval-track"><i style="left:${node.low}%;width:${node.high - node.low}%"></i></div><div class="interval-labels"><span>0%</span><span>100%</span></div><p class="hint">这是参考难度下的估计范围，不是本题得分率；区间越宽，判断越不确定。原型数值仅为示例。</p></details></div>`;
};
KG.inspector = state => {
  const node = state.nodes.find(n => n.id === state.node);
  if (!node) return `<aside class="inspector"><div class="empty-message"><strong>选择一个题型</strong><span>查看个人状态、作答依据和训练入口。</span></div></aside>`;
  const ch = KG.chapter(node.chapter);
  return `<aside class="inspector" aria-label="题型详情"><div class="inspector-scroll"><button class="text-button compact-only" data-action="map-top">返回本章图谱</button><p class="detail-location">${ch.name} / ${ch.sections[node.section]}</p><h3>${KG.escape(node.name)}</h3><div class="detail-status"><span class="badge ${node.tier}">${KG.tiers[node.tier].label}</span><span>当前学生</span></div>${KG.detailSections(state, node)}</div><footer class="inspector-footer"><p>${KG.nextText(node)}</p><button class="btn primary" data-action="train">${KG.trainLabel(node)} ${KG.icon('arrow-right', 16)}</button></footer></aside>`;
};
KG.allEvidence = state => {
  const nodeFilter = state.evidenceNode && state.nodes.find(n => n.id === state.evidenceNode);
  const rows = state.nodes.filter(n => !nodeFilter || n.id === nodeFilter.id).flatMap(n => KG.evidenceFor(n).map(row => ({ ...row, nodeName: n.name })));
  return `<section class="all-evidence"><h3>${nodeFilter ? nodeFilter.name : '本学期作答证据'}</h3><p class="muted small">${rows.length} 条示例记录 · 保留教师已确认的最终分${nodeFilter ? ' · 当前题型' : ''}</p>${nodeFilter ? '<button class="text-button" data-action="all-evidence">查看所有题型的作答</button>' : ''}${rows.length ? `<table class="evidence-table"><thead><tr><th>考试与题号</th><th>题型</th><th>最终分</th><th>作答依据</th></tr></thead><tbody>${rows.map(row => `<tr><td>${row.exam}<br><span class="muted small">${row.q}${row.note ? ` · ${row.note}` : ''}</span></td><td>${row.nodeName}</td><td class="numeric">${row.score} / ${row.fullScore} 分</td><td><button class="text-button" data-action="evidence" data-ref="${row.id}">查看作答 ${KG.icon('external', 14)}</button></td></tr>`).join('')}</tbody></table>` : '<div class="empty-message"><strong>本学期暂无作答证据</strong><span>图谱中的无证据节点不会按零分或薄弱处理。</span><button class="btn" data-action="tab" data-tab="graph">返回知识图谱</button></div>'}</section>`;
};
KG.sheetShell = (title, subtitle, content, extraFooter = '') => `<div class="overlay-shade" data-action="close-overlay"></div><section class="sheet" role="dialog" aria-modal="true" aria-labelledby="sheetTitle" tabindex="-1"><header class="sheet-header"><div><h2 id="sheetTitle">${title}</h2><p>${subtitle}</p></div><button class="icon-button" data-action="close-overlay" aria-label="关闭详情">${KG.icon('close')}</button></header><div class="sheet-content">${content}</div><footer class="sheet-footer">${extraFooter}<button class="btn" data-action="close-overlay">返回个人图谱</button></footer></section>`;
KG.evidenceSheet = function (state, ref) {
  let row, node;
  for (const n of state.nodes) {
    row = [...KG.evidenceFor(n), ...(n.id === 'r2' ? [KG.pendingEvidence(n)] : [])].find(r => r.id === ref);
    if (row) { node = n; break; }
  }
  if (!row) return '';
  const student = KG.students.find(s => s.id === state.student);
  return KG.sheetShell('原题与作答依据', `${student.name} · ${row.exam} · ${row.q}`, `<div class="detail-status"><span class="badge ${row.accepted ? row.score === row.fullScore ? 'stable' : 'weak' : 'insufficient'}">${row.accepted ? `${row.score} / ${row.fullScore} 分` : '待核对'}</span><span>${row.accepted ? '教师已确认最终分 · 已纳入本节点' : '尚未确认 · 未纳入本节点判断'}</span></div><h3>原题</h3><div class="paper-question">${KG.escape(row.stem)}</div><h3>学生作答</h3><div class="student-work"><span class="small muted">模拟作答转写 · 非真实答卷图片</span><p class="handwriting">${KG.escape(row.work)}</p></div><dl class="answer-pair"><div><dt>参考答案</dt><dd>${KG.escape(row.answer)}</dd></div><div><dt>记录状态</dt><dd>${row.accepted ? '已确认' : '待教师核对'}</dd></div></dl><h3>判断依据</h3><p class="evidence-explanation">${KG.escape(row.reason)}</p><div class="scope-line"><span>对应题型</span><strong>${KG.escape(node.name)}</strong></div>${row.accepted ? '' : '<p class="detail-empty">本条没有有效最终分。关闭详情后，图谱的观测次数和档位保持原样。</p>'}`);
};
KG.trainingSheet = function (state) {
  const student = KG.students.find(s => s.id === state.student), node = state.nodes.find(n => n.id === state.node), ch = KG.chapter(node.chapter);
  const examples = node.id === 'r2' ? [
    ['81 的算术平方根是 ______。', '同题型 · 更基础 · 难度 2.0'],
    ['若 √a = 5，求 a，并说明 a 的取值条件。', '同题型 · 难度相当 · 难度 2.8']
  ] : node.id === 'g3' ? [['长方形长为 12、宽为 5，求沿对角线折叠形成的折痕长。', '同题型 · 基础变式 · 难度 2.6']] : [];
  let candidates = '';
  if (state.candidates) {
    candidates = node.id === 'r5' ? '<h3>当前示例没有可入选题</h3><p class="evidence-explanation">示例候选与近期做过的原题重复，已被排除。保留目标缺口，返回出训练后再核对范围或题目。</p>' : examples.length ? `<h3>候选预览 · 合成示例</h3>${examples.map(([text, tag], i) => `<article class="candidate"><strong>示例候选 ${i + 1}</strong><p>${text}</p><small>${tag}</small></article>`).join('')}<p class="muted small">只展示入口如何衔接；题目尚未加入任何草稿。</p>` : '<h3>已到达训练入口</h3><p class="evidence-explanation">正式版在这里进入现有出训练流程，由教师核对候选题。本原型不替其他题型编造可用题量。</p>';
  }
  return KG.sheetShell('出训练 · 已带入当前选择', '演示训练入口，不创建草稿或训练卷', `<h3>出卷对象与范围</h3><div class="scope-line"><span>学生</span><strong>${student.name}</strong><span class="muted small" style="width:auto">${student.className} · ${student.code}</span></div><div class="scope-line"><span>教材范围</span><strong>八年级上册 / ${ch.name}</strong></div><div class="scope-line"><span>训练目标</span><div class="training-target"><span class="badge ${node.tier}">${KG.tiers[node.tier].label}</span><strong>${node.name}</strong></div></div><div class="scope-line"><span>用途</span><span style="width:auto;color:inherit">${node.tier === 'stable' ? '讲义 · 巩固练习' : node.tier === 'none' ? '训练卷 · 新练习观察' : '训练卷 · 针对练习'}</span></div><h3>继续沿用出训练设置</h3><p class="evidence-explanation">${node.tier === 'stable' ? '讲义可设置所需题量，不回收判定，不生成训练证据。' : '训练卷请求题数为 8–12 题；这 1 个目标题型只占其中相应题位。'}难度、同目标上限和近期原题排除仍在出训练中核对。只有一个目标时，不会用同类题强行凑满整卷。</p><button class="btn" data-action="candidates">${state.candidates ? '收起候选示例' : '查看候选示例'} ${KG.icon('chevron-right', 15)}</button>${candidates}`);
};
