// 本文件只含合成材料。教材归属用于布局示意，不是正式目录映射。
window.previewVolumes = [
  { short: '七上', label: '七年级上册' },
  { short: '七下', label: '七年级下册' },
  { short: '八上', label: '八年级上册' },
  { short: '八下', label: '八年级下册' },
  { short: '九上', label: '九年级上册' },
  { short: '九下', label: '九年级下册' },
];
window.previewTopics = [
  { id: 'equation', volume: 0, name: '一元一次方程', task: '从数量关系列方程，求未知量' },
  { id: 'parallel', volume: 1, name: '平行线与角', task: '利用平行线的角关系求角度' },
  { id: 'pythagoras', volume: 2, name: '勾股定理', task: '辨认直角三角形，求线段长度' },
  { id: 'linear', volume: 2, name: '一次函数', task: '求函数表达式与两图象交点' },
  { id: 'simultaneous', volume: 2, name: '二元一次方程组', task: '解方程组，说明交点坐标' },
  { id: 'parallelogram', volume: 3, name: '平行四边形', task: '利用邻角互补与对角相等求角' },
  { id: 'inverse', volume: 4, name: '反比例函数', task: '确定比例系数，求点的坐标' },
  { id: 'trig', volume: 5, name: '锐角三角函数', task: '辨认对边与斜边，求正弦值' },
  { id: 'circle', volume: 5, name: '圆与直角三角形', task: '由直径所对圆周角建立直角关系' },
];
const triangle = `<svg class="math-figure" viewBox="0 0 250 130" role="img" aria-label="直角三角形 ABC，C 为直角顶点，图形不按比例绘制">
  <path d="M45 15V110H205Z M45 99H56V110" stroke="#41565c" fill="none" stroke-width="1.7"/>
  <g fill="#41565c" font-size="14" font-family="serif"><text x="28" y="16">A</text><text x="212" y="115">B</text><text x="28" y="120">C</text></g></svg>`;
window.previewQuestions = [2024, 2025, 2026].flatMap((year, index) => {
  const n = index + 2;
  const templates = [
    {
      topics: ['equation'], tier: 'basic', type: '解方程',
      body: `<p>解方程：3x + 2 = ${3 * n + 2}。</p>`,
      answer: `移项得 3x = ${3 * n}，所以 x = ${n}。`,
    },
    {
      topics: ['parallel'], tier: 'basic', type: '角度计算',
      body: `<p>两条平行直线被第三条直线所截。已知一组同旁内角中，一个角为 ${50 + 5 * n}°，求另一个角的度数。</p>`,
      answer: `两直线平行，同旁内角互补。另一个角为 180° − ${50 + 5 * n}° = ${130 - 5 * n}°。`,
    },
    {
      topics: ['pythagoras'], tier: 'basic', type: '勾股定理求边',
      body: `<p>如图，△ABC 中，∠C = 90°，AC = ${3 * n}，BC = ${4 * n}。求 AB 的长。</p>${triangle}`,
      answer: `由勾股定理，AB² = AC² + BC² = ${25 * n * n}，所以 AB = ${5 * n}。`,
    },
    {
      topics: ['linear'], tier: 'mid', type: '待定系数法',
      body: `<p>一次函数 y = 2x + b 的图象经过点 A(1，${n + 2})。</p><p>（1）求 b 的值；（2）求图象与 x 轴交点的坐标。</p>`,
      answer: `（1）将点 A 坐标代入，得 b = ${n}。（2）令 y = 0，得 x = ${-n / 2}，交点为 (${-n / 2}，0)。`,
    },
    {
      topics: ['simultaneous'], tier: 'basic', type: '解二元一次方程组',
      body: `<p>解方程组：</p><p>x + y = ${3 * n}<br>x − y = ${n}</p>`,
      answer: `两式相加得 2x = ${4 * n}，所以 x = ${2 * n}。代回得 y = ${n}。`,
    },
    {
      topics: ['parallelogram'], tier: 'mid', type: '平行四边形性质',
      body: `<p>平行四边形 ABCD 中，∠A = ${45 + n * 5}°。求 ∠B、∠C 的度数。</p>`,
      answer: `邻角互补、对角相等，所以 ∠B = ${135 - n * 5}°，∠C = ${45 + n * 5}°。`,
    },
    {
      topics: ['inverse'], tier: 'mid', type: '反比例函数求值',
      body: `<p>反比例函数 y = k/x 的图象经过点 A(2，${3 * n})。</p><p>（1）求 k；（2）若点 B(3，m) 在图象上，求 m。</p>`,
      answer: `（1）k = 2 × ${3 * n} = ${6 * n}。（2）m = ${6 * n} ÷ 3 = ${2 * n}。`,
    },
    {
      topics: ['trig'], tier: 'basic', type: '锐角正弦值',
      body: `<p>如图，△ABC 中，∠C = 90°，BC = ${3 * n}，AB = ${5 * n}。求 sin A。</p>${triangle}`,
      answer: `sin A = BC / AB = ${3 * n} / ${5 * n} = 3/5。`,
    },
    {
      topics: ['circle'], tier: 'mid', type: '圆周角与三角形内角',
      body: `<p>AB 是圆 O 的直径，C 是圆上一点，且 C 不与 A、B 重合。已知 ∠CAB = ${30 + 5 * n}°。</p><p>求 ∠ACB 和 ∠ABC 的度数。</p>`,
      answer: `直径所对圆周角是直角，∠ACB = 90°。由三角形内角和得 ∠ABC = ${60 - 5 * n}°。`,
    },
    {
      topics: ['linear', 'simultaneous', 'equation'], tier: 'hard', type: '函数与方程综合',
      body: `<p>两条直线 l₁：y = −x + ${5 * n}，l₂：y = 2x − ${n} 相交于点 P。</p><p>（1）求点 P 的坐标；（2）当 x 为何值时，l₁ 上的点纵坐标为 ${n}？</p>`,
      answer: `（1）联立两式得 x = ${2 * n}，y = ${3 * n}，P(${2 * n}，${3 * n})。（2）令 −x + ${5 * n} = ${n}，得 x = ${4 * n}。`,
    },
    {
      topics: ['circle', 'pythagoras'], tier: 'hard', type: '圆与勾股定理综合',
      body: `<p>AB 是圆 O 的直径，C 是圆上一点。已知 AB = ${10 * n}，AC = ${6 * n}。</p><p>（1）说明 ∠ACB = 90° 的理由；（2）求 BC 的长。</p>`,
      answer: `（1）直径所对的圆周角是直角。（2）BC² = AB² − AC² = ${64 * n * n}，所以 BC = ${8 * n}。`,
    },
  ];
  // 合成卷之间保留不同出现情况，供单卷与多卷布局对照。
  const omit = index === 0 ? [3, 7] : index === 1 ? [1] : [];
  return templates.flatMap((question, questionIndex) => omit.includes(questionIndex) ? [] : [{
    ...question, id: `${year}-${questionIndex + 1}`, year, number: questionIndex + 1,
    source: `${year} 年布局示例卷`, synthetic: true,
  }]);
});
