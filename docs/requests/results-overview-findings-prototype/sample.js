// 原型专用。班级、学生、成绩和作答均为虚构。
const classRows = [
  { name: '1班', count: 32 },
  { name: '2班', count: 30 },
];
const branchGroups = [
  ['方禾','林澈','周渔','沈青','舒晴','陆星','徐言','金雨','胡成','秦远','江华','程越'],
  ['余舟','安宁','苏语','顾思','柳依','白帆','唐雪','温阳'],
];
const branchEntries = branchGroups.flatMap((names, group) => names.map((name, i) => ({
  name, cls: classRows[group].name, both: i < [7,2][group],
})));
const rootEntries = ['沈青','林澈','时安','宋知','许川'].map(name => ({ name, cls: '1班' }));
const brightEntry = { name: '叶青禾', cls: '1班' };
const sceneNames = { A:'先看发现', B:'班情短笺', C:'从作答看' };
const typeNames = { branch:'本场共性', root:'跨场反复', bright:'作答亮点' };
const typeIcons = { branch:'layers', root:'rotate-ccw', bright:'sparkles' };
function scopedFindings(cls) {
  const relevant = list => list.filter(p => cls === '全部' || p.cls === cls);
  const branches = relevant(branchEntries);
  const repeats = relevant(rootEntries);
  const bright = relevant([brightEntry]);
  const total = classRows.filter(c => cls === '全部' || c.name === cls).reduce((sum,c) => sum+c.count,0);
  const both = branches.filter(p => p.both).length;
  return [
    { id:'branch', people:branches, title:`分段函数换了取值，${both} 人两问都选错表达式`,
      source:'第 16 题（1）（2）', short:'分段函数选支',
      summary:`第 16 题先代入负数，再取分界点 0。${total} 名参考学生中，共有 ${branches.length} 人至少一问选错了分段。`,
      detail:'第（1）问代入负数，第（2）问恰好落在分界点。对照两问，可以看出学生有没有先判断取值范围。' },
    { id:'root', people:repeats, title:'合并同类根式，上次错过的学生又错了',
      source:'本次第 12 题 · 上次第 9 题', short:'合并同类根式',
      summary:`有 ${repeats.length} 人在两次练习里都把根号内的数相加了，可以对照同一人的两次写法。`,
      detail:'两次都能把根式化简，失分出现在最后合并的那一步。' },
    { id:'bright', people:bright, title:'叶青禾绕开了求根，直接凑出了目标式',
      source:'第 21 题', short:'代数式变形',
      summary:'这道题在 1 班只有 4 人拿满分，叶青禾是其中之一。',
      detail:'参考解法先求出方程的根。她先把等式两边除以 x，得到目标式需要的对称关系。' },
  ].filter(f => f.people.length);
}
function workSamples(id, p) {
  if (id === 'combine') return workSamples('root',p).slice(0,1);
  if (id === 'simplify') return [
    { q:'第 12 题', task:'化简 2√3 + √12。', work:['√12 = √(4 × 3) = √3','2√3 + √3 = 3√3'],
      note:'把 √4 化简为 2 时漏写了系数，后续合并沿用了这个结果。' },
  ];
  if (id === 'branch') return [
    { q:'第 16 题（1）', task:'当 x < 0 时，f(x) = x − 1；当 x ≥ 0 时，f(x) = x² + 1。求 f(−2)。',
      work:['x = −2', 'f(−2) = (−2)² + 1 = 5'], note:'−2 小于 0，应使用 x − 1，得到 −3。' },
    { q:'第 16 题（2）', task:'沿用上题的函数，求 f(0)。',
      work:p.both ? ['x = 0', 'f(0) = 0 − 1 = −1'] : ['0 ≥ 0', 'f(0) = 0² + 1 = 1'],
      note:p.both ? '0 属于 x ≥ 0 的一段，代入后应得 1。' : '这一问选对了表达式。' },
  ];
  if (id === 'root') return [
    { q:'本次 · 第 12 题', task:'化简 2√3 + √12。', work:['√12 = 2√3','2√3 + 2√3 = 4√6'], note:'系数相加后应为 4√3，根号内的 3 保持原值。' },
    { q:'上次 · 第 9 题', task:'化简 √8 + √2。', work:['√8 = 2√2','2√2 + √2 = 3√4'], note:'上次也在最后一步把两个被开方数相加了。' },
  ];
  return [{ q:'第 21 题', task:'已知 x² − 5x + 1 = 0，求 x² + 1/x² 的值。',
    work:['x ≠ 0，两边同除以 x','x + 1/x = 5','x² + 1/x² = 5² − 2 = 23'],
    note:'得分 6 / 6。先由常数项判断 x ≠ 0，再用完全平方公式，一步也不用解根。' }];
}
