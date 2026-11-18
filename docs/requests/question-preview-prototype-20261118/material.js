// 三种原型共用同一组示例资料。所有几何图由下方坐标绘制。
const questions = [
  {
    number: 15, kind: '解答题', difficulty: '2.9', relation: '更基础', match: '1级 · 同题型',
    fit: '适合 1 人 · 新练习 1', figure: true,
    lead: '如图，△<em>ABC</em> 在正方形网格中，点 <em>A</em> 的坐标为（0，3），每格边长为 1。',
    parts: ['在图中建立平面直角坐标系。', '写出点 <em>B</em> 和点 <em>C</em> 的坐标。', '作出 △<em>ABC</em> 关于 <em>x</em> 轴的对称图形 △<em>A′B′C′</em>。'],
    answers: [
      ['建立坐标系', '从 A 向下数 3 格得到原点 O。过 O 画水平的 x 轴与竖直的 y 轴，向右、向上分别为正方向。'],
      ['读出点的坐标', '从 O 向左 3 格、向下 1 格到达 B，因此 B（−3，−1）。向右、向上各 1 格到达 C，因此 C（1，1）。'],
      ['作出对称三角形', '关于 x 轴对称时，横坐标相同，纵坐标互为相反数。标出 A′（0，−3）、B′（−3，1）、C′（1，−1），依次连线。']
    ],
    result: 'B（−3，−1），C（1，1）'
  },
  {
    number: 16, kind: '解答题', difficulty: '6.5', relation: '相当', match: '1级 · 同题型',
    fit: '适合 1 人 · 新练习 1',
    lead: '在平面直角坐标系中，点 <em>A</em>（−2，4）和点 <em>B</em>（−4，2）是线段的两个端点。',
    parts: ['求线段 <em>AB</em> 的中点 <em>M</em> 的坐标。', '分别写出 <em>A</em>、<em>B</em> 关于 <em>x</em> 轴的对称点，并求对称后线段的长度。'],
    paragraphs: [
      '中点的横、纵坐标分别取两个端点相应坐标的平均数。横坐标是（−2−4）÷2＝−3，纵坐标是（4＋2）÷2＝3，所以 M 的坐标为（−3，3）。',
      '关于 x 轴对称时，各点到 x 轴的距离相等，位置处在轴的另一侧，横坐标保持不变。由此得 A′（−2，−4），B′（−4，−2）。',
      '从 A′ 到 B′，水平方向相差 2 个单位，竖直方向也相差 2 个单位。由勾股定理可得 A′B′＝√(2²＋2²)＝2√2。也可先求出 AB 的长度，再利用轴对称保持长度的性质。'
    ]
  },
  {
    number: 17, kind: '填空题', difficulty: '3.2', relation: '更基础', match: '2级 · 同目标',
    fit: '适合 1 人 · 新练习 1', lead: '点 <em>P</em>（−3，2）关于 <em>y</em> 轴的对称点的坐标是 ______。', parts: []
  }
];

function figure(answer) {
  const description = answer
    ? '带坐标轴的网格。实线为三角形 ABC，虚线为关于 x 轴的对称三角形。'
    : '无坐标轴的正方形网格。B 在 A 左三格、下四格，C 在 A 右一格、下两格。';
  return '<figure class="plot"><canvas data-plot="' + (answer ? 'answer' : 'stem') +
    '" role="img" aria-label="' + description + '"></canvas><figcaption>' +
    (answer ? '实线为原图，虚线为对称图' : '第 15 题图') + '</figcaption></figure>';
}

function stem(q, includeFigure = true) {
  const body = '<div class="stem"><p class="lead"><b>' + q.number + '.</b> ' + q.lead + '</p>' +
    q.parts.map((s, i) => '<p>（' + (i + 1) + '）' + s + '</p>').join('') + '</div>';
  return q.figure && includeFigure ? '<div class="stem-layout">' + body + figure(false) + '</div>' : '<div class="plain-stem">' + body + '</div>';
}

function solution(q, includeFigure = true) {
  if (q.paragraphs) {
    return '<div class="original-answer"><div class="source-tools"><h4>参考解答</h4>' +
      '<button data-action="source" type="button" aria-pressed="false">看含题面的原文</button></div>' +
      '<div class="source-stem" hidden>' + stem(q, false) + '</div>' +
      q.paragraphs.map(s => '<p>' + s + '</p>').join('') + '</div>';
  }
  if (!q.answers) {
    return '<div class="empty-answer"><h4>暂无参考答案</h4><p>这道题目前只收录了题面。</p></div>';
  }
  return '<div class="solution"><div class="answer-top"><div class="answer-key"><span>第（2）问 · 坐标</span><strong>' + q.result +
    '</strong></div></div><div class="solution-body"><ol class="steps">' +
    q.answers.map(([title, body]) => '<li><h4>' + title + '</h4><p>' + body + '</p></li>').join('') +
    '</ol>' + (includeFigure ? figure(true) : '') + '</div></div>';
}

function drawPlots() {
  document.querySelectorAll('canvas[data-plot]').forEach(canvas => {
    const size = canvas.clientWidth;
    if (!size) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = canvas.height = Math.round(size * ratio);
    const ctx = canvas.getContext('2d');
    ctx.scale(canvas.width / 200, canvas.height / 200);
    const xy = ([x,y]) => [100 + x * 18, 100 - y * 18];
    const line = (points, color, width, dash = []) => {
      ctx.beginPath();
      points.map(xy).forEach(([x,y], i) => i ? ctx.lineTo(x,y) : ctx.moveTo(x,y));
      ctx.strokeStyle = color; ctx.lineWidth = width; ctx.setLineDash(dash); ctx.stroke();
    };
    for (let i = -5; i <= 5; i++) {
      line([[i,-5],[i,5]], '#d9dfeb', .85);
      line([[-5,i],[5,i]], '#d9dfeb', .85);
    }
    const answer = canvas.dataset.plot === 'answer';
    const label = (string, pt, dx, dy, color, font = 'italic 15px Cambria, serif') => {
      const [x,y] = xy(pt); ctx.fillStyle = color; ctx.font = font; ctx.fillText(string, x+dx, y+dy);
    };
    if (answer) {
      line([[-5,0],[5.15,0],[4.9,.13]], '#70788e', 1.2);
      line([[0,-5],[0,5.15],[.14,4.9]], '#70788e', 1.2);
      label('x',[5,0],0,14,'#596278');
      label('y',[0,5],6,0,'#596278');
      label('O',[0,0],3,14,'#596278','12px Cambria, serif');
    }
    function triangle(points, labels, color, fill, dash) {
      const closed = [...points, points[0]];
      line(closed, color, 2.4, dash); ctx.fillStyle = fill; ctx.fill();
      points.forEach((pt, i) => {
        const [x,y] = xy(pt); ctx.beginPath(); ctx.arc(x,y,2.6,0,2*Math.PI); ctx.fillStyle = color; ctx.fill();
        label(labels[i],pt,i === 1 ? -19 : 5,i === 0 && !dash.length ? -4 : 4,color);
      });
    }
    triangle([[0,3],[-3,-1],[1,1]],['A','B','C'],'#394568','#53639816',[]);
    if (answer) triangle([[0,-3],[-3,1],[1,-1]],['A′','B′','C′'],'#5149b3','#5751bf12',[5,3]);
  });
}
