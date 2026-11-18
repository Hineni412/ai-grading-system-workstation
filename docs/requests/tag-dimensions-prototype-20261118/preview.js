// 比较题库八个维度的选中外观。所有题目、人数和标签都只用于这个原型。
const dimensions = ['题型', '知识点', '能力', '思想', '方法', '模型', '特殊考法', '错因'];
const sections = ['全部章节', '1 探索勾股定理', '2 验证勾股定理'];
const questions = [
  [1, '梯子长 5 米，底端距墙 3 米。梯子顶端距地面多少米？', '作辅助线转化后勾股求边', '勾股定理', '运算能力', '数形结合', '构造直角三角形', '梯墙模型', '实际应用', '斜边辨认错误'],
  [1, '用四个直角边长为 3 和 4 的全等直角三角形拼成弦图。怎样用面积关系验证勾股定理？', '弦图拼图中的面积推理', '面积恒等关系', '推理能力', '数形结合', '面积法', '弦图模型', '一题多解', '遗漏面积项'],
  [1, '长方形的长为 12、宽为 5。连接一组对角顶点，求对角线的长。', '作辅助线转化后勾股求边', '勾股定理', '运算能力', '转化思想', '构造直角三角形', '矩形模型', '图形变式', '平方计算错误'],
  [2, '三边长为 8、15、17 的三角形是否为直角三角形？说明理由。', '由三边判定直角三角形', '勾股定理的逆定理', '推理能力', '转化思想', '平方比较', '三边判定', '逆向判断', '最长边选错'],
  [2, '在边长为 1 的方格纸上，三点坐标为 (0,0)、(3,1)、(2,4)。判断它们是否构成直角三角形。', '网格中的直角判断', '勾股定理的逆定理', '几何直观', '数形结合', '平方比较', '网格模型', '图形变式', '最长边选错'],
];
const classes = ['全部', '9班', '10班'];
const classSizes = [94, 48, 46];
const needsAttention = [19, 11, 8];
const picked = dimensions.map(() => new Set());
const searches = ['', ''];
const assemblyClasses = new Set(['9班']);
let section = 0;
let active = 0;
let scope = 0;
const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const scopeQuestions = () => questions.filter(row => !section || row[0] === section);
const matches = (row, except = -1) => picked.every((values, i) => i === except || !values.size || values.has(row[i + 2]));

function renderDimensions() {
  $$('.dimensions button').forEach((button, i) => {
    button.setAttribute('aria-selected', String(i === active));
    button.tabIndex = i === active ? 0 : -1;
    button.querySelector('sup').textContent = picked[i].size || '';
    button.setAttribute('aria-label', dimensions[i] + (picked[i].size ? '，已选 ' + picked[i].size + ' 项' : ''));
  });
  $('#tags').setAttribute('aria-labelledby', 'dim-' + active);
}

function renderTags() {
  const values = new Map([...picked[active]].map(value => [value, 0]));
  for (const row of scopeQuestions().filter(row => matches(row, active))) {
    const value = row[active + 2];
    values.set(value, (values.get(value) || 0) + 1);
  }
  const groups = new Map();
  const query = (searches[active] || '').trim();
  for (const [value, count] of [...values].sort((a, b) => b[1] - a[1])) {
    if (!value.includes(query)) continue;
    const row = questions.find(row => row[active + 2] === value);
    const group = active < 2 ? sections[row[0]] : '';
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push('<button type="button" class="tag" data-value="' + value
      + '" aria-pressed="' + picked[active].has(value) + '">' + value + '<small>' + count + '</small></button>');
  }
  $('#clear-dim').setAttribute('aria-pressed', String(!picked[active].size));
  $('#clear-dim').setAttribute('aria-label', '不限' + dimensions[active]);
  $('#range-hint').textContent = section ? '所选章节涉及的标签' : '可在左侧选择章节';
  $('#search').hidden = active >= 2;
  $('#search').placeholder = '搜' + dimensions[active];
  $('#search').setAttribute('aria-label', $('#search').placeholder);
  $('#search').value = searches[active] || '';
  $('#tag-list').innerHTML = groups.size
    ? (active < 2 ? '<h3>第一章 勾股定理</h3>' : '')
      + [...groups].map(([group, items]) => '<div class="tag-group">' + (group ? '<small>' + group + '</small>' : '') + items.join('') + '</div>').join('')
    : '<p class="empty">当前范围没有匹配的标签。</p>';
}

function renderSelection() {
  const chips = picked.flatMap((values, i) => [...values].map(value =>
    '<button type="button" data-index="' + i + '" data-value="' + value + '" aria-label="移除' + value + '">' + value + ' ×</button>'));
  $('#selection').hidden = !chips.length;
  $('#selection').innerHTML = '<small>已选</small>' + chips.join('');
  const rows = scopeQuestions().filter(row => matches(row));
  $('#total').textContent = '共 ' + rows.length + ' 题';
  $('#questions').innerHTML = rows.length
    ? rows.map(row => '<li><small>例题 ' + (questions.indexOf(row) + 1) + '</small><span>' + row[1] + '</span></li>').join('')
    : '<li class="empty">没有同时满足这些条件的例题。</li>';
  $$('#chapters button').forEach((button, i) => {
    button.setAttribute('aria-pressed', String(section === i));
    button.querySelector('small').textContent = questions.filter(row => (!i || row[0] === i) && matches(row)).length + ' 题';
  });
}

function render() {
  renderDimensions();
  renderTags();
  renderSelection();
}

function renderClasses() {
  $$('.single').forEach(group => [...group.children].forEach((button, i) => {
    button.setAttribute('aria-checked', String(i === scope));
    button.tabIndex = i === scope ? 0 : -1;
  }));
  $('#attention').textContent = needsAttention[scope] + ' 人';
  $('#single-result').textContent = '当前查看' + (scope ? classes[scope] : '全部班级') + '的学情';
  $$('.multi input[value]').forEach(input => {
    input.checked = assemblyClasses.has(input.value);
    input.disabled = input.checked && assemblyClasses.size === 1;
    input.parentElement.title = input.disabled ? '组卷至少保留一个班' : '';
  });
  $('#all-classes').checked = assemblyClasses.size === 2;
  $('#all-classes').indeterminate = assemblyClasses.size === 1;
  $('#multi-result').textContent = '合计 ' + [...assemblyClasses].reduce((sum, name) => sum + classSizes[classes.indexOf(name)], 0) + ' 人';
}

$('.dimensions').innerHTML = dimensions.map((name, i) =>
  '<button role="tab" type="button" id="dim-' + i + '" aria-controls="tags">' + name + '<sup></sup></button>').join('');
$('#chapters').innerHTML = sections.map((name, i) =>
  (i === 1 ? '<p class="chapter-title">第一章 勾股定理</p>' : '') +
  '<button type="button" data-section="' + i + '">' + name + '<small></small></button>').join('');
$$('.single').forEach(group => {
  group.innerHTML = classes.map(name => '<button type="button" role="radio">' + name + '</button>').join('');
  group.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (button) { scope = [...group.children].indexOf(button); renderClasses(); }
  });
});
$('.multi').addEventListener('change', event => {
  const input = event.target;
  if (input.id === 'all-classes') {
    if (input.checked) classes.slice(1).forEach(name => assemblyClasses.add(name));
    else [...assemblyClasses].slice(1).forEach(name => assemblyClasses.delete(name));
  } else if (input.checked) assemblyClasses.add(input.value);
  else assemblyClasses.delete(input.value);
  renderClasses();
});
$('.dimensions').addEventListener('click', event => {
  const tab = event.target.closest('[role=tab]');
  if (tab) { active = Number(tab.id.slice(4)); render(); }
});
$('#chapters').addEventListener('click', event => {
  const button = event.target.closest('button');
  if (button) { section = Number(button.dataset.section); render(); }
});
$('#tag-list').addEventListener('click', event => {
  const value = event.target.closest('button')?.dataset.value;
  if (!value) return;
  if (picked[active].has(value)) picked[active].delete(value);
  else picked[active].add(value);
  render();
  ($('#tag-list button[data-value="' + value + '"]') || $('#clear-dim')).focus({ preventScroll: true });
});
$('#selection').addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  picked[Number(button.dataset.index)].delete(button.dataset.value);
  render();
  ($('#selection button') || $('#clear-dim')).focus({ preventScroll: true });
});
$('#clear-dim').onclick = () => { picked[active].clear(); render(); };
$('#search').oninput = event => { searches[active] = event.target.value; renderTags(); };

const variants = ['A', 'B', 'C'];
function showVariant(key) {
  document.body.dataset.style = variants.includes(key) ? key : 'A';
  $$('.switcher button').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.variant === document.body.dataset.style)));
  $('.dimensions').setAttribute('aria-orientation', document.body.dataset.style === 'C' ? 'vertical' : 'horizontal');
}
function chooseVariant(key) {
  const url = new URL(location.href);
  url.searchParams.set('variant', key);
  history.replaceState(null, '', url);
  showVariant(key);
}
$('.switcher').addEventListener('click', event => {
  if (event.target.dataset.variant) chooseVariant(event.target.dataset.variant);
});
document.addEventListener('keydown', event => {
  if (event.altKey || event.ctrlKey || event.metaKey || event.target.matches('input, textarea, [contenteditable]')) return;
  const group = event.target.closest('[role=tablist], [role=radiogroup], .switcher');
  const vertical = group?.getAttribute('aria-orientation') === 'vertical';
  const arrowKeys = vertical ? ['ArrowUp', 'ArrowDown'] : ['ArrowLeft', 'ArrowRight'];
  if (group && [...arrowKeys, 'Home', 'End'].includes(event.key)) {
    event.preventDefault();
    const buttons = [...group.querySelectorAll('button')];
    const at = buttons.indexOf(event.target);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
      : (at + (event.key === arrowKeys[0] ? -1 : 1) + buttons.length) % buttons.length;
    buttons[next].click();
    buttons[next].focus();
  } else if (!group && ['ArrowLeft', 'ArrowRight'].includes(event.key)) {
    event.preventDefault();
    chooseVariant(variants[(variants.indexOf(document.body.dataset.style) + (event.key === 'ArrowRight' ? 1 : 2)) % 3]);
  }
});
showVariant(new URL(location.href).searchParams.get('variant'));
renderClasses();
render();
