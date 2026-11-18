// All examples are synthetic. Reloading starts the same demo again.
const focal = 18;
const paperStates = { pending: '待认领', archived: '已弃用', matched: '已匹配', invalid: '无效' };
const url = new URL(location.href);
const state = {
  layout: url.searchParams.get('variant') === 'B' ? 'B' : 'A',
  screen: 'preflight', modal: '', filter: 'todo', modalFilter: 'pending',
  selected: focal, decision: '', side: 'front', disposition: 'pending', owner: '',
  notice: '', info: '', bulkTab: 'overview', lastFocus: '', student: ''
};
const students = ['示例学生 17', '示例学生 18'];
const papers = Array.from({length: 18}, (_, i) => {
  const id = i + 1;
  const file = id <= 9 ? 'A' : 'B';
  const firstPage = ((id - 1) % 9) * 2 + 1;
  return { id, number: '#' + String(id).padStart(3, '0'), file: '演示扫描 ' + file + '.pdf',
    pages: '第 ' + firstPage + '–' + (firstPage + 1) + ' 页',
    student: id <= 16 ? '示例学生 ' + String(id).padStart(2,'0') : '' };
});
function statusOf(id) {
  if (id === focal) return state.disposition;
  return id === 17 ? 'invalid' : 'matched';
}
function filtered(key) {
  return papers.filter(p => {
    const s = statusOf(p.id);
    if (key === 'all') return true;
    if (key === 'done') return s !== 'pending';
    if (key === 'todo' || key === 'pending') return s === 'pending';
    if (key === 'auto') return false;
    return s === key;
  }).reverse();
}
function chosen() { return papers.find(p => p.id === state.selected); }
function assignedName(p) { return p.id === focal ? state.owner : p.student; }
function button(action, label, cls = '', symbol = '', extra = '') {
  return '<button type="button" class="btn ' + cls + '" data-do="' + action + '" ' + extra + '>' +
    (symbol ? icon(symbol) : '') + label + '</button>';
}
function statusTag(status) {
  return '<span class="tag ' + status + '">' + paperStates[status] + '</span>';
}
function sampleSheet(p) {
  const back = state.side === 'back';
  const name = assignedName(p) || '＿＿＿';
  const frontLeft = '<h4>一、代数运算 <small>（25 分）</small></h4><p><b>1.</b> 先化简，再求值。</p><div class="formula">(2<i>a</i> + 3)(2<i>a</i> − 3) − 4<i>a</i>(<i>a</i> − 1)</div><p>其中 <i>a</i> = 2。请写出计算过程。</p><p class="pencil">解：原式 = 4a² − 9 − 4a² + 4a</p><div class="answer-lines"></div>';
  const frontRight = '<h4>二、一次函数 <small>（25 分）</small></h4><p><b>2.</b> 已知直线经过点 A(0, 2) 和 B(2, 0)。</p><p>（1）求这条直线所表示的一次函数表达式。</p><p>（2）求 △AOB 的面积，并说明理由。</p><div class="graph" aria-label="示例坐标图"><i class="axis-y"></i><i class="axis-x"></i><i class="slope"></i><b class="lab-a">A</b><b class="lab-b">B</b><b class="lab-o">O</b></div>';
  const backLeft = '<h4>三、几何推理 <small>（25 分）</small></h4><p><b>3.</b> 在直角三角形 ABC 中，∠C = 90°，AC = 6，BC = 8。</p><p>（1）求斜边 AB 的长度。</p><p>（2）求这个三角形斜边上的高。</p><p class="pencil">解：AB² = AC² + BC²</p><div class="answer-lines"></div>';
  const backRight = '<h4>四、应用题 <small>（25 分）</small></h4><p><b>4.</b> 甲、乙两班分别参加图书整理活动。甲班已整理 20 本，每分钟整理 6 本。乙班同时开始，每分钟整理 8 本。</p><p>（1）写出两班整理图书数量与时间的关系式。</p><p>（2）经过多少分钟，两班整理的数量相同？</p><div class="answer-lines"></div>';
  return '<article class="paper-sheet" aria-label="合成数学答卷' + (back ? '反' : '正') + '面"><div class="paper-meta"><span>八年级 · 数学</span><span>综合练习 / ' + (back ? '反面' : '正面') + '</span></div><h3>八年级数学阶段练习</h3><div class="exam-fields">班级　＿＿＿＿　　 姓名　' + name + '　　 学号　＿＿＿＿</div><div class="sheet-cols"><section>' + (back ? backLeft : frontLeft) + '</section><section>' + (back ? backRight : frontRight) + '</section></div><div class="sheet-foot">数学练习卷　·　' + (back ? 2 : 1) + ' / 2</div></article>';
}
