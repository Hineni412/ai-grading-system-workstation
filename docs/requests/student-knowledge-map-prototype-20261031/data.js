/* 固定的合成样本，不读取真实学生、成绩或模型。 */
window.KG = {
  tiers: {
    weak: { label: '明显薄弱', short: '薄弱', order: 0 },
    unsteady: { label: '还不稳', short: '不稳', order: 1 },
    stable: { label: '较稳定', short: '稳定', order: 3 },
    insufficient: { label: '证据不足', short: '待观察', order: 2 },
    none: { label: '尚无作答证据', short: '无证据', order: 4 }
  },
  students: [
    { id: 'lin', name: '林沐阳', code: '示例01', className: '9 班', recent: '最近两场表现接近' },
    { id: 'chen', name: '陈知夏', code: '示例02', className: '9 班', recent: '最近一场有所进步' },
    { id: 'zhou', name: '周予安', code: '示例03', className: '10 班', recent: '基础题表现较稳定' },
    { id: 'xu', name: '许星禾', code: '示例04', className: '10 班', recent: '仍需观察同类题表现' },
    { id: 'gu', name: '顾言川', code: '示例05', className: '9 班', recent: '有几类题反复失分' },
    { id: 'shen', name: '沈清越', code: '示例06', className: '10 班', recent: '本学期暂无作答证据' }
  ],
  chapters: [
    { id: 'c1', number: '一', name: '勾股定理', sections: ['探索勾股定理', '能得到直角三角形吗', '勾股定理的应用'], items: [
      ['g1', '勾股定理求边长', 0, 'stable'], ['g2', '勾股定理的逆定理', 1, 'unsteady'],
      ['g3', '折叠中的线段关系', 2, 'weak'], ['g4', '最短路径的计算', 2, 'insufficient'],
      ['g5', '网格中的距离', 0, 'stable'], ['g6', '实际情境中的勾股定理', 2, 'stable'] ] },
    { id: 'c2', number: '二', name: '实数', sections: ['平方根', '立方根', '实数'], items: [
      ['r1', '算术平方根的含义', 0, 'unsteady'], ['r2', '平方根与算术平方根', 0, 'weak'],
      ['r3', '立方根的求法', 1, 'stable'], ['r4', '立方根的实际应用', 1, 'insufficient'],
      ['r5', '实数大小比较', 2, 'weak'], ['r6', '实数的分类', 2, 'stable'] ] },
    { id: 'c3', number: '三', name: '位置与坐标', sections: ['确定位置', '平面直角坐标系', '轴对称与坐标变化'], items: [
      ['p1', '有序数对确定位置', 0, 'stable'], ['p2', '点的坐标与象限', 1, 'stable'],
      ['p3', '坐标轴上的点', 1, 'weak'], ['p4', '关于坐标轴对称', 2, 'unsteady'],
      ['p5', '图形平移与坐标变化', 2, 'stable'], ['p6', '坐标中的线段长度', 1, 'none'] ] },
    { id: 'c4', number: '四', name: '一次函数', sections: ['函数', '一次函数的图象', '一次函数的应用'], items: [
      ['f1', '函数关系的判断', 0, 'stable'], ['f2', '一次函数图象与性质', 1, 'unsteady'],
      ['f3', '用待定系数法求解析式', 1, 'weak'], ['f4', '函数与方程的联系', 2, 'insufficient'],
      ['f5', '一次函数的实际应用', 2, 'unsteady'], ['f6', '函数图象的交点', 1, 'stable'] ] },
    { id: 'c5', number: '五', name: '二元一次方程组', sections: ['方程组', '解方程组', '实际应用'], items: [
      ['e1', '方程组解的判断', 0, 'none'], ['e2', '代入法解方程组', 1, 'none'], ['e3', '方程组的实际应用', 2, 'none'] ] },
    { id: 'c6', number: '六', name: '数据的分析', sections: ['平均水平', '中位数与众数', '数据的离散程度'], items: [
      ['d1', '加权平均数', 0, 'none'], ['d2', '中位数与众数', 1, 'none'], ['d3', '方差的比较', 2, 'none'] ] },
    { id: 'c7', number: '七', name: '证明', sections: ['定义与命题', '证明的依据', '平行线的证明'], items: [
      ['t1', '命题真假的判断', 0, 'none'], ['t2', '反例的构造', 1, 'none'], ['t3', '平行线的判定', 2, 'none'] ] },
    { id: 'c8', number: '八', name: '综合与实践', sections: [], items: [] }
  ]
};
KG.escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
KG.baseNodes = KG.chapters.flatMap(ch => ch.items.map(([id, name, section, tier]) => ({ id, name, section, tier, chapter: ch.id })));
KG.nodesFor = function (studentId) {
  const index = KG.students.findIndex(s => s.id === studentId);
  return KG.baseNodes.map((node, i) => {
    let tier = node.tier;
    if (index === 5) tier = 'none';
    else if (tier !== 'none' && index > 0) {
      const choices = ['stable', 'weak', 'unsteady', 'insufficient', 'stable'];
      if ((i + index) % 3 === 0) tier = choices[(i + index) % choices.length];
    }
    const counts = { weak: [3, 0], unsteady: [4, 2], stable: [4, 4], insufficient: [1, 0], none: [0, 0] }[tier];
    const range = { weak: [29, 56], unsteady: [46, 71], stable: [78, 94], insufficient: [23, 84], none: [null, null] }[tier];
    return { ...node, tier, observations: counts[0], full: counts[1], low: range[0], high: range[1] };
  });
};
KG.counts = nodes => Object.fromEntries(Object.keys(KG.tiers).map(t => [t, nodes.filter(n => n.tier === t).length]));
KG.chapter = id => KG.chapters.find(ch => ch.id === id);
KG.paths = {
  home: '<path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1Z"/>',
  file: '<path d="M14 2H5a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V9Z"/><path d="M14 2v7h7M7 14h10M7 18h7"/>',
  check: '<path d="m4 12 5 5L20 6"/><path d="M20 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h9"/>',
  chart: '<path d="M3 3v18h18M8 16V9M13 16V5M18 16v-5"/>',
  book: '<path d="M12 7v14M3 3h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5v16h-5a4 4 0 0 0-4 2 4 4 0 0 0-4-2H3Z"/>',
  layers: '<path d="m12 3 10 5-10 5L2 8ZM2 12l10 5 10-5M2 16l10 5 10-5"/>',
  map: '<rect x="8" y="2" width="8" height="5" rx="1"/><rect x="2" y="17" width="7" height="5" rx="1"/><rect x="15" y="17" width="7" height="5" rx="1"/><path d="M12 7v5H5v5M12 12h7v5"/>',
  settings: '<path d="M9 3h6l1 3 3 1 2 5-2 5-3 1-1 3H9l-1-3-3-1-2-5 2-5 3-1Z"/><circle cx="12" cy="12" r="3"/>',
  'arrow-left': '<path d="m12 5-7 7 7 7M5 12h15"/>',
  'arrow-right': '<path d="m12 5 7 7-7 7M19 12H4"/>',
  'chevron-left': '<path d="m15 5-7 7 7 7"/>',
  'chevron-right': '<path d="m9 5 7 7-7 7"/>',
  close: '<path d="m6 6 12 12M6 18 18 6"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7v1"/>',
  eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
  external: '<path d="M15 3h6v6M21 3l-9 9M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>'
};
KG.icon = (name, size = 18) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${KG.paths[name] || KG.paths.info}</svg>`;
KG.icons = root => root.querySelectorAll('[data-icon]').forEach(el => { el.innerHTML = KG.icon(el.dataset.icon); });
