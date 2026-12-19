'use strict'

// 每个班内编号代表一名虚构学生。同一错法仅展示一份代表答卷。
const types = [
  '概念/定理混淆或误用', '公式/运算法则错用', '思路/建模/辅助线受阻',
  '漏分类讨论/漏解', '审题偏差/抄录错漏', '图形/图象信息误读',
  '漏判限制条件/未验根取舍', '符号与变向失误', '漏项/漏乘/系数失误',
  '代入/回代失误', '常规计算/化简失误', '跳步/省略关键过程',
  '缺少推理依据或前提', '做了一半没做完', '书写/作图不规范',
  '未作答/全部作废', '仅有错答，过程原因未明'
]

// 方括号标出红框所在笔迹，空括号标记应有作答的留白。
const questions = [
  {
    no: 21, grade: '九上', step: '用配方法解一元二次方程',
    text: '用配方法解方程 x² + 6x + 5 = 0。', solution: '移项得 x² + 6x = −5，两边同时加 9，得到 (x + 3)² = 4，所以 x = −1 或 −5。',
    cases: [
      { type: 7, count: 8, base: '七上', action: '移项未变号',
        note: '把 +5 移到等号右边时仍写成了 +5，应该改成 −5。',
        ink: ['x² + 6x + 5 = 0', 'x² + 6x = [+5]', '(x + 3)² = 14'],
        prior: { exam: '期中练习', no: 16, ink: ['2x + 7 = 3', '2x = 3 [+ 7]', 'x = 5'] } },
      { type: 1, count: 6, action: '配方时只加了 6 的一半，漏了平方',
        note: '一次项系数是 6，配方要加 3²，这里只加了 3。',
        ink: ['x² + 6x = -5', 'x² + 6x [+ 3] = -5 + 3', '(x + 3)² = -2'] }
    ]
  },
  {
    no: 18, grade: '八上', step: '去分母解分式方程',
    text: '解分式方程 3/(x − 2) + 1 = 2/(x − 2)。', solution: '去分母得 3 + (x − 2) = 2，解得 x = 1，经检验符合题意。',
    cases: [
      { type: 8, count: 7, base: '七上', action: '去分母漏乘整数项',
        note: '去分母时，左边的 1 也要乘以 (x − 2)。',
        ink: ['3/(x-2) + 1 = 2/(x-2)', '3 + [1] = 2'] },
      { type: 11, count: 5, action: '漏写验根步骤',
        note: '解出 x = 1 后漏了检验，需确认它使原方程成立且分母不为零。',
        ink: ['3 + x - 2 = 2', 'x = 1', '[]'] }
    ]
  },
  {
    no: 22, grade: '九上', step: '开平方求两个根',
    text: '已知 (x − 2)² = 9，求方程的所有实数根。', solution: 'x − 2 = ±3，解得 x = 5 或 −1。',
    cases: [
      { type: 3, count: 6, action: '开平方漏掉负根',
        note: '开平方时只取了 3，漏掉了 −3 对应的根 x = −1。',
        ink: ['(x - 2)² = 9', 'x - 2 = [3]', 'x = 5'] },
      { type: 7, count: 4, base: '七上', action: '移项未变号',
        note: '将 −2 移到右边要加 2，这里仍写成了减 2。',
        ink: ['(x - 2)² = 9', 'x - 2 = ±3', 'x = ±3 [- 2]'] }
    ]
  },
  {
    no: 20, grade: '八下', step: '求一次函数解析式',
    text: '直线 y = kx + b 经过 A(1, 3)、B(2, 5)，求直线的解析式。', solution: '由 k + b = 3，2k + b = 5，解得 k = 2，b = 1，所以 y = 2x + 1。',
    cases: [
      { type: 9, count: 5, base: '七下', action: '回代时用错系数',
        note: '把 k = 2 代回第二个方程时，2k 应为 4，不能只写 2。',
        ink: ['2k + b = 5', 'k = 2', 'b = 5 - [2] = 3'] },
      { type: 4, count: 4, action: '抄错已知点的坐标',
        note: '题目给的是 B(2, 5)，列式时把纵坐标抄成了 3。',
        ink: ['A(1,3)   B(2,[3])', 'k + b = 3', '2k + b = 3'] }
    ]
  },
  {
    no: 23, grade: '九上', step: '根据面积列二次方程',
    text: '长方形的长比宽多 3 cm，面积为 40 cm²，求它的宽。', solution: '设宽为 x cm，则 x(x + 3) = 40，舍去负根 −8，宽为 5 cm。',
    cases: [
      { type: 2, count: 5, action: '把面积列成周长',
        note: '40 表示面积，应该用长乘宽，这里列成了周长。',
        ink: ['[2(x + x + 3)] = 40', '4x + 6 = 40'] },
      { type: 6, count: 3, action: '没有按实际长度舍根',
        note: '宽不能是负数，需要舍去 −8 这个根。',
        ink: ['x(x + 3) = 40', '(x - 5)(x + 8) = 0', 'x = 5     [x = -8]'] }
    ]
  },
  {
    no: 19, grade: '八下', step: '读图确定函数增减性',
    text: '图中直线从左到右经过 (0, 2)、(2, 0)，判断 k 的符号并写出与 x 轴的交点。', solution: '直线从左到右下降，所以 k < 0，与 x 轴交于 (2, 0)。',
    cases: [
      { type: 5, count: 4, action: '把下降看成上升',
        note: '直线从左到右下降，斜率应为负数。',
        ink: ['y = kx + 2', '[k > 0]', '(2,0)'] },
      { type: 14, count: 3, base: '七下', action: '坐标缺少括号',
        note: '交点的横、纵坐标要写在同一对括号里。',
        ink: ['k < 0', 'A [2 , 0]'] }
    ]
  },
  {
    no: 17, grade: '八下', step: '用勾股定理求斜边',
    text: '直角三角形的两条直角边长为 3 和 4。写出依据并求斜边 c。', solution: '由勾股定理得 c² = 3² + 4² = 25，故 c = 5。',
    cases: [
      { type: 0, count: 4, action: '把斜边当作直角边',
        note: '斜边是 c，两条直角边的平方应该相加。',
        ink: ['c² = [4² - 3²]', 'c² = 7'] },
      { type: 12, count: 2, action: '未写出所用定理',
        note: '算出了斜边长，但漏写了依据“勾股定理”。',
        ink: ['[]', 'c² = 3² + 4²', 'c = 5'] }
    ]
  },
  {
    no: 16, grade: '九上', step: '计算一元二次方程的判别式',
    text: '用判别式判断 x² − 5x + 6 = 0 的实数根个数。', solution: '判别式为 25 − 24 = 1，大于零，方程有两个不相等的实数根。',
    cases: [
      { type: 10, count: 3, base: '七上', action: '乘法算错',
        note: '4 × 1 × 6 等于 24，这里算成了 26。',
        ink: ['(-5)² - 4 × 1 × 6', '= 25 - [26]', '= -1'] },
      { type: 13, count: 2, action: '只列式没有继续判断',
        note: '只列出了判别式，还需要算出它的值并判断根的个数。',
        ink: ['(-5)² - 4 × 1 × 6', '[]'] }
    ]
  },
  {
    no: 15, grade: '八上', step: '提取公因式分解因式',
    text: '分解因式 3x² − 6x。', solution: '提取公因式 3x，得到 3x(x − 2)。',
    cases: [
      { type: 8, count: 3, action: '提取公因式后漏除系数',
        note: '提取 3x 后，第二项 −6x 也要除以 3x，括号里应写 −2。',
        ink: ['3x² - 6x', '= 3x(x [- 6])'] },
      { type: 16, count: 1, resultOnly: true,
        note: '只写了错误结果，没有计算过程，无法判断哪一步出错。',
        ink: ['[3x(x + 1)]'] }
    ]
  },
  {
    no: 24, grade: '九上', step: '将二次函数化为顶点式',
    text: '将 y = x² + 4x + 1 化为顶点式。', solution: '加上 4 再减去 4，得到 y = (x + 2)² − 3。',
    cases: [
      { type: 1, count: 2, action: '配方后没有减去补上的数',
        note: '配成 (x + 2)² 后多了 4，常数项还要减去 4。',
        ink: ['y = x² + 4x + 1', '= (x + 2)² [+ 1]'] },
      { type: 15, count: 1, resultOnly: true, note: '作答区留白，没有写出配方过程或结果。', ink: ['[]'] }
    ]
  }
]

/**
 * @typedef {object} Sample
 * @property {number} no
 * @property {string} id
 * @property {number[]} students
 * @property {number} type
 * @property {string[]} ink
 * @property {string} note
 * @property {string} [base]
 * @property {string} [action]
 * @property {{exam: string, no: number, ink: string[]}} [prior]
 */
/** @type {Sample[]} */
const records = questions.flatMap(({ no, cases }, index) => {
  let offset = index * 3
  return cases.map(item => {
    const students = Array.from({ length: item.count }, () => ++offset)
    return { ...item, no, students, id: no + '-' + item.type }
  })
})
/** @param {number} no */
function question(no) {
  const item = questions.find(q => q.no === no)
  if (!item) throw new Error('题号不在示例中')
  return item
}
/** @param {Sample[]} items */
const count = items => new Set(items.flatMap(r => r.students)).size
/** @param {number} no */
const byStep = no => records.filter(r => r.no === no)
/** @param {number} type */
const byType = type => records.filter(r => r.type === type)

/** @param {string} selector @param {ParentNode} [parent] */
function element(selector, parent = document) {
  const node = parent.querySelector(selector)
  if (!(node instanceof HTMLElement)) throw new Error('缺少页面元素 ' + selector)
  return node
}

/** @type {Record<string, string>} */
const icons = {
  chart: 'M4 19V5 M4 19H21 M9 14v-4 M14 14V4 M19 14V8',
  books: 'M4 4h4v16H4z M8 4h4v16H8z M14 5l4-1 4 15-4 1z',
  board: 'M3 4h18v13H3z M2 4h20 M12 17v4 M8 21h8 M8 12l3-3 3 2 3-4',
  fork: 'M3 12h5c5 0 2-7 7-7h6 M3 12h5c5 0 2 7 7 7h6 M18 2l3 3-3 3 M18 16l3 3-3 3',
  info: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M12 11v5 M12 7.5v.3',
  help: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M9 9a3 3 0 1 1 5 2.3c-1 .8-2 1-2 2.5 M12 16.5v.2',
  flask: 'M9 3h6 M10 3v6L4 18a2 2 0 0 0 2 3h12a2 2 0 0 0 2-3l-6-9V3 M7 14h10',
  back: 'M15 5l-7 7 7 7', next: 'M9 5l7 7-7 7', arrow: 'M3 12h18 M14 5l7 7-7 7',
  expand: 'M4 9V4h5 M15 4h5v5 M20 15v5h-5 M9 20H4v-5',
  add: 'M12 4v16 M4 12h16', close: 'M6 6l12 12 M6 18L18 6',
  check: 'M4 12l5 5 11-11', repeat: 'M20 9a8.4 8.4 0 1 0 0 6 M20 4v5h-5 M12 8v4l3 2',
  paper: 'M6 3h8l5 5v13H5V3z M14 3v6h5 M9 13h6 M9 17h4',
  scan: 'M3 8V4h4 M17 4h4v4 M21 16v4h-4 M7 20H3v-4 M3 12h18',
  single: 'M4 4h16v16H4z M8 9h8 M8 14h5', split: 'M3 4h18v16H3z M11 4v16',
  group: 'M15 21v-2c0-5-12-5-12 0v2 M13 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M16 4a4 4 0 0 1 0 7 M17 15q4 0 4 5'
}
/** @param {string} name */
const icon = name => `<svg class="icon" aria-hidden="true" viewBox="0 0 24 24"><path d="${icons[name]}"/></svg>`
document.querySelectorAll('[data-icon]').forEach(el => el.outerHTML = icon(el.getAttribute('data-icon') || ''))

// 模拟笔迹以独立笔画绘制，按字符位置测量红框，不依赖手写字体或图片文件。
/** @type {Record<string, string>} */
const strokes = {
  '0': 'M12 2C1 -2 -2 26 8 23C16 21 19 1 11 2',
  '1': 'M3 8Q8 5 12 1L8 23',
  '2': 'M2 7C6 -1 18 -1 14 8Q12 13 1 22Q6 21 16 22',
  '3': 'M3 5C17 -4 18 7 8 11C22 10 11 30 1 21',
  '4': 'M11 1L1 16L17 15M14 7L11 24',
  '5': 'M16 2L5 3L3 12C16 4 17 23 6 23Q3 23 1 21',
  '6': 'M15 1C7 3 -3 22 6 23C15 25 19 7 4 13',
  '7': 'M2 3L17 2Q9 12 6 23',
  '8': 'M11 11C28 -7 -4 1 8 11C26 26 -8 28 5 15L11 11',
  '9': 'M14 10C6 18 -1 11 5 4C11 -2 21 2 6 24',
  '²': 'M1 0Q8 -8 9 -2Q9 0 1 6L10 5',
  x: 'M2 10Q6 4 10 16Q13 26 17 21M16 8Q13 6 8 16Q3 25 0 21',
  y: 'M2 8C1 26 9 23 14 9Q10 36 0 29',
  b: 'M7 0L2 22C5 7 17 5 15 14Q12 24 3 22',
  c: 'M15 10C10 3 -1 15 3 21Q7 25 15 19',
  k: 'M7 0L2 23M17 8L5 17M9 14L16 23',
  A: 'M0 23L12 2L16 23M5 15L14 14', B: 'M5 3L2 23M3 4C20 -3 19 9 6 12C22 8 15 24 2 23',
  '(': 'M12 0Q0 14 8 26', ')': 'M6 0Q14 13 2 27', ',': 'M5 21L2 26',
  '+': 'M1 14L17 13M10 6L9 21', '-': 'M1 14L16 13',
  '±': 'M1 10L17 9M10 3L9 16M1 21L16 20', '=': 'M1 11L17 10M1 18L17 17',
  '×': 'M3 7L15 20M16 7L2 20', '/': 'M14 0L1 25', '<': 'M16 6L2 14L15 21', '>': 'M3 7L16 14L2 22'
}
/** @param {string[]} lines */
function paper(lines) {
  const rows = lines.map((line, row) => {
    let x = 63 + row * 11, start = 0, box = ''
    const y = 52 + (3 - lines.length) * 33 + row * 68
    const paths = [...line].map((ch, i) => {
      if (ch === '[') { start = x; return '' }
      if (ch === ']') {
        box = `<rect x="${start - 7}" y="${y - 14}" width="${(x - start || 225) + 13}" height="52" rx="4"/>`
        return ''
      }
      const point = `translate(${x} ${y + (i * 3 + row) % 5 - 2}) rotate(${(i * 5 + row) % 7 - 3})`
      x += ch === ' ' ? 11 : '(),²'.includes(ch) ? 15 : 23
      return strokes[ch] ? `<path transform="${point}" d="${strokes[ch]}"/>` : ''
    }).join('')
    return paths + box
  }).join('')
  return `<svg class="paper" viewBox="0 0 620 250" role="img" aria-label="模拟答卷，${lines.join('，').replaceAll('[]', '留白').replaceAll('<', '&lt;')}">
    <path class="lines" d="M0 93H620M0 161H620M0 229H620"/>
    <g class="hand">${rows}</g></svg>`
}

const state = {
  page: 'diagnosis', fused: false, dimension: 'step', current: records[0], narrowed: false,
  traceAll: false, lesson: /** @type {Sample[]} */ ([]), bank: 21
}
const view = element('#view')
const dialog = /** @type {HTMLDialogElement} */ (element('dialog'))
dialog.addEventListener('close', () => {
  if (!dialog.open) dialog.replaceChildren()
})
const help = element('#help')
const statusText = element('#status')
const helpText = {
  count: '失分人数按学生去重，同一人可能出现在多行。观测人数指有可核对作答的人数。未归因表示还不能确定错在哪一步。解法待核表示解题方法仍需老师确认。未观测表示没有这一步的作答证据。',
  trace: '只把能从作答确定的错法连到根因。跨场再错表示同一名学生在另一场考试也犯过相同的错，可以对照两次答卷。',
  bank: '原题入库后即可使用。归并只决定题型名称，不改变题干、答案或评分。'
}
/** @param {keyof helpText} topic */
const tip = topic => `<button class="icon-btn tip" data-help="${topic}" aria-label="查看说明" aria-expanded="false">${icon('help')}</button>`
/** @param {boolean} yes */
const pressed = yes => `aria-pressed="${yes}"`
/** @param {number|string} n */
const num = n => `<span class="num">${n}</span>`
const exam = `<div class="exam">${icon('paper')}九年级数学综合练习<span>九（2）班</span></div>`
/** @param {{no:number}} r */
const label = r => `第 ${r.no} 题`
/** @param {Sample} r */
const note = r => `<div class="note">${icon('scan')}<span>${r.note}</span></div>`
/** @param {string} id */
function lookup(id) {
  const item = records.find(r => r.id === id)
  if (!item) throw new Error('找不到这份示例答卷')
  return item
}

/** @param {typeof questions[number]} q */
function questionText(q) {
  const graph = q.no === 19 ? `<svg class="graph" viewBox="0 0 128 100" role="img" aria-label="直线经过纵轴上的 2 和横轴上的 2">
    <path d="M4 68H121l-5 -3 M24 98V3l-3 5 M8 9L106 96"/>
    <text x="7" y="28">2</text><text x="69" y="85">2</text><text x="112" y="86">x</text><text x="31" y="13">y</text></svg>` : ''
  return `<div class="question"><span>${q.text}</span>${graph}</div>`
}

function ranking() {
  const { dimension, current } = state
  const steps = dimension === 'step'
  const rows = (steps ? questions.map(q => byStep(q.no)) : types.map((_, i) => byType(i)))
    .filter(list => list.length).sort((a, b) => count(b) - count(a))
  const peak = count(rows[0])
  return `<aside class="panel ranking">
    <div class="rank-switch">
      <div class="app-segmented" role="group" aria-label="统计维度">
        <button data-dim="step" ${pressed(steps)}>关键步骤</button>
        <button data-dim="type" ${pressed(!steps)}>错误类型 <span class="num">${types.length}</span></button>
      </div>${tip('count')}
    </div>
    <div class="rank-grid rank-head"><span>${steps ? '步骤动作' : '失误机制'}</span><span>失分人数</span><span>题号</span></div>
    <div class="rank-body">${rows.map(list => {
      const first = list[0]
      const numbers = list.map(r => r.no).filter((n, i, a) => a.indexOf(n) === i).sort((a, b) => a - b)
      return `<button class="rank-grid rank" data-rank="${first.id}" ${pressed(list.includes(current))}>
        <span>${steps ? question(first.no).step : types[first.type]}</span>
        <span class="bar-count"><span class="bar" style="width:${count(list) / peak * 100}%"></span>${num(count(list))} 人</span>
        <span class="num">${numbers.join('、')}</span>
      </button>`
    }).join('')}</div>
  </aside>`
}

/** @param {Sample[]} list */
function evidence(list) {
  const r = state.current
  const pos = list.indexOf(r)
  const inLesson = state.lesson.includes(r)
  const pager = list.length > 1 ? `<div class="pager">
    <button class="icon-btn" data-move="-1" aria-label="上一份答卷">${icon('back')}</button>
    ${num(pos + 1 + ' / ' + list.length)}
    <button class="icon-btn" data-move="1" aria-label="下一份答卷">${icon('next')}</button>
  </div>` : ''
  return `<section class="evidence">
    <div class="evidence-tools">
      <h3>典型答卷</h3><span class="muted">${label(r)}</span>
      <span class="subject">${state.dimension === 'type' && state.page === 'diagnosis' ? question(r.no).step : types[r.type]}</span>
      ${r.prior ? `<button class="repeat" data-action="prior">${icon('repeat')}跨场再错</button>` : ''}
      <div class="push"></div>${pager}
      <button class="icon-btn" data-action="expand" aria-label="放大答卷" title="放大答卷">${icon('expand')}</button>
    </div>
    <div class="crop">${paper(r.ink)}</div>
    <div class="evidence-foot">
      ${note(r)}
      <button class="btn ${inLesson ? '' : 'primary'}" data-action="add">
        ${icon(inLesson ? 'check' : 'add')}${inLesson ? '已加入讲评' : '加入讲评'}</button>
    </div>
  </section>`
}

function related() {
  return state.dimension === 'step' ? byStep(state.current.no) : byType(state.current.type)
}

function samples() {
  if (state.page === 'trace') return state.traceAll ? byStep(state.current.no) : [state.current]
  return state.narrowed ? [state.current] : related()
}

function diagnosis() {
  const { current, dimension, fused, narrowed } = state
  const q = question(current.no)
  const steps = dimension === 'step'
  const group = related()
  const scope = steps ? q.step : types[current.type]
  const filter = group.length > 1 ? `<div class="filters" role="group" aria-label="交叉定位">
    <span class="muted">${steps ? '错误类型' : '关键步骤'}</span>
    <button data-filter="all" ${pressed(!narrowed)}>全部</button>
    ${group.map(r => `<button data-filter="${r.id}" ${pressed(narrowed && r === current)}>
      ${steps ? types[r.type] : question(r.no).step} ${num(count([r]))} 人</button>`).join('')}
  </div>` : ''
  return `<div class="toolbar">
    ${exam}<span class="muted">${icon('group')}${count(records)} 人失分</span>
    <div class="app-segmented push" role="group" aria-label="页面方案">
      <button data-mode="solo" ${pressed(!fused)}>${icon('single')}独立错因页签</button>
      <button data-mode="fused" ${pressed(fused)}>${icon('split')}试题诊断 + 错因融合</button>
    </div>
  </div>
  <div class="workspace">
    ${ranking()}
    <article class="panel detail">
      <div class="selection">
        <div class="row"><h2>${scope}</h2><span class="total">${num(count(group))} 人失分</span>
          ${current.action ? `<button class="link push" data-page="trace">追溯根因${icon('arrow')}</button>` : ''}
        </div>
        ${filter}
      </div>
      ${fused ? `<section class="diagnostic">
        <div class="row">
          <h3>${label(q)}</h3><span class="muted">${q.grade}　${count(byStep(q.no))} 人失分</span>
          <button class="link push" data-action="answer">参考解答</button>
          ${bankItems.has(q.no) ? `<button class="link" data-action="classify">${escapeText(typeName(q.no) || '归并题型')}${icon('arrow')}</button>` : ''}
        </div>
        ${questionText(q)}
      </section>` : ''}
      ${evidence(samples())}
    </article>
  </div>`
}

function trace() {
  const { current, traceAll } = state
  const q = question(current.no)
  const list = byStep(q.no)
  const roots = list.filter(r => r.action)
  return `<div class="toolbar">
    ${exam}
    <label class="step-select push">关键步骤
      <select aria-label="选择溯源步骤" id="step">${questions.map(item =>
        `<option value="${item.no}" ${q === item ? 'selected' : ''}>${label(item)}　${item.step}</option>`).join('')}</select>
    </label>
  </div>
  <article class="panel trace">
    <div class="chain">
      <div class="row"><h2>失分表现</h2>${tip('trace')}</div>
      <h2 class="root-title">错误根因</h2>
      <button class="origin" data-node="all" ${pressed(traceAll)}>
        <span class="muted">${q.grade}　${label(q)}</span>
        <span class="row"><strong>${q.step}</strong><span class="push">${num(count(list))} 人</span></span>
      </button>
      <svg class="connector" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        ${roots.length === 2
          ? '<path d="M0 50H30C58 50 42 24 70 24H98M89 19L98 24L89 29 M30 50C58 50 42 76 70 76H98M89 71L98 76L89 81"/>'
          : '<path d="M0 50H98M89 40L98 50L89 60"/>'}
      </svg>
      <div class="roots">${roots.map(r => `<button class="root" data-node="${r.id}" ${pressed(!traceAll && r === current)}>
        <span class="kind">${r.base ? r.base + '基础步骤' : '本步新方法'}</span>
        <strong>${r.action}</strong><span class="mechanism">${types[r.type]}</span>
        ${r.prior ? `<span class="repeat">${icon('repeat')}其中 1 人跨场再错</span>` : ''}
        <span class="push">${num(count([r]))} 人</span>
      </button>`).join('')}</div>
    </div>
    ${evidence(samples())}
  </article>`
}

const bankItems = new Map([
  [21, '配方法解一元二次方程'], [22, '直接开平方法解一元二次方程']
])
const catalogue = [...bankItems.values(), '因式分解法解一元二次方程']
const drafts = new Map()
const decisions = new Map()
/** @param {number} no */
const typeName = no => decisions.get(no)?.name
const stillOpen = () => [...bankItems.keys()].filter(no => !decisions.has(no))
/** @param {string} s */
const escapeText = s => s.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;')

function bank() {
  const no = state.bank
  const q = question(no)
  const saved = decisions.get(no)
  const pending = stillOpen()
  if (!drafts.has(no)) drafts.set(no, { mode: 'merge', target: bankItems.get(no), title: '' })
  const draft = drafts.get(no)
  const merge = draft.mode === 'merge'
  const options = [...catalogue, ...[...decisions.values()].filter(d => d.mode === 'new').map(d => d.name)]
  if (!options.includes(draft.target)) draft.target = bankItems.get(no)
  return `<div class="toolbar">
    <h2>题库</h2><span>九上数学　解一元二次方程</span>${tip('bank')}
    <span class="push ready">${icon('check')}已入库，可直接选用</span>
  </div>
  <div class="panel bank">
    <section class="original">
      <div class="row"><h2>同小节新题</h2>${pending.length ? `<span class="muted">${pending.length} 题待归并</span>` : ''}</div>
      <div class="choices">${[...bankItems.keys()].map(n =>
        `<button data-bank="${n}" ${pressed(n === no)}>${typeName(n) ? icon('check') : ''}第 ${n} 题</button>`).join('')}</div>
      <div class="row source">${icon('paper')}九年级数学综合练习　${label(q)}</div>
      ${questionText(q)}
      <h3>参考解答</h3><p>${q.solution}</p>
      <button class="link" data-action="inspect">查看本题错因${icon('arrow')}</button>
    </section>
    <section class="decision">
      ${saved ? `<h2>${saved.mode === 'new' ? '已采纳为新题型' : '已并入已有题型'}</h2>
        <p class="result">${escapeText(saved.name)}</p>
        <div class="row">
          ${saved.mode === 'new' && [...decisions.values()].some(d => d !== saved && d.name === saved.name)
            ? '<span class="muted">其他题已并入这个题型，需先撤销其他题的归并。</span>'
            : '<button class="btn" data-action="undo">撤销归并</button>'}
          ${pending.length ? `<button class="btn primary" data-bank="${pending[0]}">处理下一题${icon('arrow')}</button>` : ''}
        </div>` : `<h2>归并题型</h2>
        <div class="app-segmented" role="group" aria-label="归并方式">
          <button data-choice="merge" ${pressed(merge)}>并入已有题型</button>
          <button data-choice="new" ${pressed(!merge)}>采纳为新题型</button>
        </div>
        <form id="decision">
          ${merge ? `<fieldset><legend>本小节已有题型</legend>
            ${options.map(name => `<label class="option"><input type="radio" name="target" value="${escapeText(name)}"
              ${name === draft.target ? 'checked' : ''}>${escapeText(name)}</label>`).join('')}
          </fieldset>` : `<label for="new-name">新题型名称</label>
            <input id="new-name" type="text" maxlength="32" autocomplete="off" value="${escapeText(draft.title)}" aria-describedby="error">
            <div role="alert" id="error"></div>`}
          <button type="submit" class="btn primary">${merge ? '确认并入' : '确认采纳'}</button>
        </form>`}
    </section>
  </div>`
}

function saveDecision() {
  const no = state.bank
  const draft = drafts.get(no)
  const name = draft.mode === 'new' ? draft.title.trim() : draft.target
  if (draft.mode === 'new') {
    const duplicate = catalogue.includes(name) || [...decisions.values()].some(d => d.name === name)
    if (!name || duplicate) {
      const field = element('#new-name')
      element('#error').textContent = !name ? '请填写新题型名称。' : '已有同名题型，请改名或选择并入。'
      field.setAttribute('aria-invalid', 'true')
      field.focus()
      return
    }
  }
  decisions.set(no, { mode: draft.mode, name })
  render()
  element('.decision .btn', view).focus()
  statusText.textContent = '第 ' + no + ' 题已归入' + name
}

/** @param {string} title @param {string} content */
function openDialog(title, content, wide = false) {
  closeTip()
  dialog.classList.toggle('wide', wide)
  dialog.innerHTML = `<div class="dialog-head">
    <h2 id="dialog-title">${title}</h2>
    <button class="icon-btn push" data-action="close" autofocus aria-label="关闭">${icon('close')}</button>
  </div><div class="dialog-body">${content}</div>`
  if (!dialog.open) dialog.showModal()
}

/** @param {Sample} item */
function lesson(item) {
  const q = question(item.no)
  openDialog('课堂讲评', `<div class="lesson">
    <nav aria-label="讲评大纲">
      ${state.lesson.map(r => `<button data-slide="${r.id}" ${pressed(r === item)}>${label(r)}<span>${types[r.type]}</span></button>`).join('')}
    </nav>
    <section>
      ${questionText(q)}
      ${paper(item.ink)}
      ${note(item)}
      <p>${q.solution}</p>
    </section>
  </div>`, true)
}

/** @param {string} action @param {HTMLButtonElement} button */
function act(action, button) {
  const r = state.current
  const q = question(r.no)
  switch (action) {
    case 'about':
      openDialog('原型说明', '<p>学生、答卷和试题均为虚构。加入讲评与归并题型只影响本页，刷新后恢复初始示例。</p>')
      break
    case 'expand':
      openDialog(label(r) + '　模拟答卷', paper(r.ink) + note(r), true)
      break
    case 'answer':
      openDialog(label(q) + '　参考解答', questionText(q) + `<p>${q.solution}</p>`)
      break
    case 'prior':
      if (!r.prior) break
      openDialog('跨场再错', `<div class="comparison">
        <section><h3>${r.prior.exam}　第 ${r.prior.no} 题</h3>${paper(r.prior.ink)}</section>
        <section><h3>本场　${label(r)}</h3>${paper(r.ink)}</section>
      </div><p>同一名学生两次移项都保留了原来的符号。</p>`, true)
      break
    case 'add':
      if (!state.lesson.includes(r)) {
        state.lesson.push(r)
        updateLesson()
        button.classList.remove('primary')
        button.innerHTML = icon('check') + '已加入讲评'
      }
      lesson(r)
      break
    case 'lesson':
      lesson(state.lesson.includes(r) ? r : state.lesson[0])
      break
    case 'close':
      dialog.close()
      break
    case 'classify':
      state.bank = r.no
      navigate('bank')
      break
    case 'inspect':
      if (state.bank !== r.no) select(byStep(state.bank)[0])
      state.fused = true
      state.dimension = 'step'
      navigate('diagnosis')
      break
    case 'undo':
      decisions.delete(state.bank)
      render()
      element('[data-choice][aria-pressed="true"]', view).focus()
      statusText.textContent = '已撤销归并'
      break
  }
}

function updateLesson() {
  document.querySelectorAll('[data-action="lesson"]').forEach(el => el.toggleAttribute('hidden', !state.lesson.length))
  element('#lesson-count').textContent = String(state.lesson.length || '')
}

/** @param {Sample} record */
function select(record) {
  state.current = record
  state.narrowed = false
  state.traceAll = !record.action
}

/** @param {string} page */
function navigate(page) {
  if (page === 'trace') state.traceAll = !state.current.action
  if (page === 'diagnosis' && state.page === 'trace') state.narrowed = !state.traceAll && related().length > 1
  state.page = page
  render()
}

function render() {
  closeTip()
  const previous = document.activeElement
  const scroll = view.querySelector('.rank-body')?.scrollTop || 0
  document.querySelectorAll('[data-page]').forEach(button => {
    const target = button.closest('.rail') && state.page === 'trace' ? 'diagnosis' : state.page
    if (button.getAttribute('data-page') === target) button.setAttribute('aria-current', 'page')
    else button.removeAttribute('aria-current')
  })
  alignIndicator()
  const page = state.page === 'bank' ? bank : state.page === 'trace' ? trace : diagnosis
  view.innerHTML = page()
  const body = view.querySelector('.rank-body')
  if (body) {
    body.scrollTop = scroll
    const active = element('[aria-pressed="true"]', body)
    active.scrollIntoView({ block: 'nearest' })
  }
  if (previous instanceof HTMLElement && !previous.isConnected) {
    const key = Object.keys(previous.dataset)[0]
    const replacement = key && [...view.querySelectorAll('button')].find(el => el.dataset[key] === previous.dataset[key])
    const focus = previous.id ? document.getElementById(previous.id) : replacement
    const destination = focus || element('.tabs [aria-current]')
    destination.focus({ preventScroll: true })
  }
}

/** @type {HTMLElement | null} */
let owner = null
let hideTimer = 0
function closeTip() {
  clearTimeout(hideTimer)
  if (!owner) return
  owner.setAttribute('aria-expanded', 'false')
  owner.removeAttribute('aria-describedby')
  help.hidden = true
  owner = null
}

/** @param {HTMLElement} target */
function showTip(target) {
  closeTip()
  owner = target
  owner.setAttribute('aria-expanded', 'true')
  owner.setAttribute('aria-describedby', 'help')
  help.textContent = helpText[/** @type {keyof helpText} */ (target.dataset.help)]
  help.hidden = false
  const box = target.getBoundingClientRect()
  help.style.left = Math.min(box.left, innerWidth - help.offsetWidth - 16) + 'px'
  help.style.top = (box.bottom + help.offsetHeight + 12 > innerHeight
    ? box.top - help.offsetHeight - 6 : box.bottom + 6) + 'px'
}

document.addEventListener('mouseover', event => {
  if (!(event.target instanceof Element)) return
  const target = event.target.closest('[data-help]')
  if (target instanceof HTMLElement && owner !== target) showTip(target)
  if (target || help.contains(event.target)) clearTimeout(hideTimer)
})
document.addEventListener('mouseout', event => {
  if (!(event.target instanceof Node)) return
  if (owner && (owner.contains(event.target) || help.contains(event.target))) {
    hideTimer = setTimeout(closeTip, 160)
  }
})
document.addEventListener('focusin', event => {
  if (event.target instanceof HTMLElement && event.target.matches('[data-help]')) showTip(event.target)
  else closeTip()
})
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') closeTip()
})
window.addEventListener('resize', closeTip)
document.addEventListener('click', event => {
  if (!(event.target instanceof Element)) return
  const button = event.target.closest('button')
  if (!button?.dataset.help) closeTip()
  if (!button) return
  const d = button.dataset
  if (d.help) return showTip(button)
  if (d.page) return navigate(d.page)
  if (d.action) return act(d.action, button)
  if (d.slide) {
    lesson(lookup(d.slide))
    element('[aria-pressed="true"]', dialog).focus()
    return
  }
  if (d.mode) state.fused = d.mode === 'fused'
  if (d.dim && state.dimension !== d.dim) {
    state.dimension = d.dim
    state.narrowed = related().length > 1
  }
  if (d.rank) select(lookup(d.rank))
  if (d.filter) {
    state.narrowed = d.filter !== 'all'
    if (state.narrowed) state.current = lookup(d.filter)
  }
  if (d.move) {
    const list = samples()
    const pos = (list.indexOf(state.current) + Number(d.move) + list.length) % list.length
    state.current = list[pos]
  }
  if (d.node) {
    state.traceAll = d.node === 'all'
    if (!state.traceAll) state.current = lookup(d.node)
  }
  if (d.bank) state.bank = Number(d.bank)
  if (d.choice) drafts.get(state.bank).mode = d.choice
  if (button.type === 'submit' && button.form) return
  render()
  if (d.choice === 'new') element('#new-name').focus()
})

view.addEventListener('change', event => {
  const el = event.target
  if (!(el instanceof HTMLSelectElement || el instanceof HTMLInputElement)) return
  if (el.id === 'step') {
    select(byStep(Number(el.value))[0])
    render()
  }
  if (el.name === 'target') drafts.get(state.bank).target = el.value
})
view.addEventListener('input', event => {
  if (!(event.target instanceof HTMLInputElement) || event.target.id !== 'new-name') return
  drafts.get(state.bank).title = event.target.value
  event.target.removeAttribute('aria-invalid')
  element('#error').textContent = ''
})
view.addEventListener('submit', event => {
  event.preventDefault()
  saveDecision()
})

const tabs = element('.tabs')
function alignIndicator() {
  const active = element('[aria-current]', tabs)
  tabs.style.setProperty('--tab-start', active.offsetLeft + 'px')
  tabs.style.setProperty('--tab-width', active.offsetWidth + 'px')
}
new ResizeObserver(alignIndicator).observe(tabs)
render()
