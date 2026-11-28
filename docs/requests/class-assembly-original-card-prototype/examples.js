const examExamples = [
  {
    exam: '第10周练习', item: '20(4)', part: 4, kind: '解答题', points: 2, rate: 2,
    classes: [['9班', 4, 36], ['10班', 0, 28]],
    causes: [['审题与条件', 20, 'warning'], ['过程与依据', 4, 'text-muted'], ['未作答', 37, 'danger']],
    review: 3, advice: '未作答人数最多，可先配更基础的题。', recent: true,
  },
  {
    exam: '第10周练习', item: '20(3)', part: 3, kind: '解答题', points: 3, rate: 9,
    classes: [['9班', 11, 36], ['10班', 6, 28]],
    causes: [['审题与条件', 18, 'warning'], ['过程与依据', 23, 'text-muted'], ['未作答', 17, 'danger']],
    review: 2, advice: '失分多出在过程与依据，可配同题型的变式。', recent: true,
  },
  {
    exam: '第10周练习', item: '20(2)', part: 2, kind: '解答题', points: 2, rate: 31,
    classes: [['9班', 34, 36], ['10班', 27, 28]],
    causes: [['审题与条件', 8, 'warning'], ['计算与化简', 30, 'accent'], ['未作答', 10, 'danger']],
    advice: '计算失分最多，可配同类型的计算变式。', recent: true,
  },
  {
    exam: '第6周练习', item: '18(2)', part: 2, kind: '解答题', points: 3, rate: 38,
    classes: [['9班', 42, 34], ['10班', 32, 25]],
  },
]

const exampleParts = [
  '求点 A 和点 B 的坐标。',
  '当点 P 的横坐标为 4 时，求矩形 OMPN 的面积。',
  '设点 P 的横坐标为 <i>t</i>，矩形 OMPN 的面积为 <i>S</i>。写出 <i>S</i> 关于 <i>t</i> 的表达式，并说明 <i>t</i> 的取值范围。',
  '在线段 AB 上是否存在点 P，使矩形 OMPN 的面积为 16？如果存在，求出所有满足条件的点 P 的坐标。再在 <i>x</i> 轴上取点 Q，使 Q 的横坐标比 M 大 2，求此时线段 PQ 的长度。',
]

function questionPaper(question) {
  if (question.exam === '第6周练习') return `
    <div class="paper-text">
      <p>18. 在平面直角坐标系中，直线 <i>y</i> = −<i>x</i> + 6 分别交 <i>x</i> 轴和 <i>y</i> 轴于 A、B 两点，O 为坐标原点。</p>
      <ol class="subquestions">
        <li>求 A、B 两点的坐标。</li>
        <li class="current-part">设点 P 在线段 AB 上，过 P 作 PC⊥OA 于点 C。若 △OPC 的面积为 4，求点 P 的坐标。</li>
      </ol>
    </div>`
  return `
    <div class="paper-text">
      <p>20. 如图，在平面直角坐标系中，O 为坐标原点，直线
        <math aria-label="y 等于负二分之一 x 加六"><mi>y</mi><mo>=</mo><mo>−</mo><mfrac><mn>1</mn><mn>2</mn></mfrac><mi>x</mi><mo>+</mo><mn>6</mn></math>
        分别交 <i>x</i> 轴、<i>y</i> 轴于 A、B 两点。点 P 从 B 沿线段 BA 向 A 移动。</p>
      <p>过 P 分别向两坐标轴作垂线，垂足为 M、N。研究点 P 移动时，矩形 OMPN 的面积与点 P 的位置之间的关系。</p>
      <figure class="question-figure">
        <canvas width="960" height="544" role="img" aria-label="图 1。点 P 在线段 AB 上，M 和 N 分别为 P 在横轴和纵轴上的垂足，与原点 O 组成矩形。"></canvas>
      </figure>
      <ol class="subquestions">
        ${exampleParts.map((text, index) => `<li${question.part === index + 1 ? ' class="current-part"' : ''}>${text}</li>`).join('')}
      </ol>
    </div>`
}

function drawQuestionDiagram(container) {
  const canvas = container.querySelector('canvas')
  if (!canvas) return
  const pen = canvas.getContext('2d')
  pen.scale(2, 2)
  const ink = getComputedStyle(canvas).color
  const accent = getComputedStyle(canvas).getPropertyValue('--color-accent').trim()

  function line(points, color = ink, width = 1.6) {
    pen.beginPath()
    pen.strokeStyle = color
    pen.lineWidth = width
    pen.moveTo(...points[0])
    for (const point of points.slice(1)) pen.lineTo(...point)
    pen.stroke()
  }

  const startX = 77, startY = 222, scale = 27
  const ax = startX + 12 * scale, by = startY - 6 * scale
  const px = startX + 4 * scale, py = startY - 4 * scale
  pen.fillStyle = 'rgb(81 81 205 / 10%)'
  pen.fillRect(startX, py, px - startX, startY - py)
  line([[startX, py], [px, py], [px, startY]], accent, 1.7)
  line([[46, startY], [445, startY]])
  line([[startX, 244], [startX, 27]])
  line([[438, startY - 4], [445, startY], [438, startY + 4]])
  line([[startX - 4, 34], [startX, 27], [startX + 4, 34]])
  line([[startX, by], [ax, startY]], ink, 1.9)

  const points = [
    ['O', startX, startY, -17, 17], ['M', px, startY, -4, 19], ['A', ax, startY, -4, 19],
    ['N', startX, py, -18, 5], ['B', startX, by, -18, 4], ['P', px, py, 8, -7],
  ]
  pen.font = 'italic 16px "Cambria Math", serif'
  pen.fillStyle = ink
  for (const [label, x, y, dx, dy] of points) {
    pen.beginPath()
    pen.arc(x, y, 2.4, 0, 2 * Math.PI)
    pen.fill()
    pen.fillText(label, x + dx, y + dy)
  }
  pen.fillText('x', 450, startY + 5)
  pen.fillText('y', startX + 8, 35)
  pen.fillStyle = getComputedStyle(canvas).getPropertyValue('--color-text-muted').trim()
  pen.font = '13px "Microsoft YaHei UI", sans-serif'
  pen.fillText('图 1', 228, 256)
}

const candidateAnswers = {
  'candidate-1': {
    title: '候选 1 · 选择题',
    text: [
      '答案　A. 3√2 + √10',
      '代入点 B(2, 0) 得 <i>k</i> = −3，因此 A(1, 3)。将 A 关于 <i>y</i> 轴对称得 A′(−1, 3)，于是 AC + BC = A′C + BC ≥ A′B。',
      '直线 A′B 与 <i>y</i> 轴的交点可以取作 C。此时 A′B = 3√2，AB = √10，周长最小值为 3√2 + √10。',
    ],
  },
  'candidate-2': {
    title: '候选 2 · 解答题',
    text: [
      '答案　P(4, 4)',
      '设 P(<i>x</i>, <i>y</i>)。因为 OA = OB = 8，△AOP 的面积为 4<i>y</i>，△BOP 的面积为 4<i>x</i>。两面积相等时，<i>x</i> = <i>y</i>。',
      '又因为 P 在线段 AB 上，所以 <i>x</i> + <i>y</i> = 8，可得 <i>x</i> = <i>y</i> = 4。',
    ],
  },
}
