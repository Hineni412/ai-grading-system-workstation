// data.js — all synthetic mock data for the prototype. No real names or data.
window.PROTO = window.PROTO || {};
PROTO.data = (function () {
  var seed = 20261110;
  function R() { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648; }
  function ri(a, b) { return a + Math.floor(R() * (b - a + 1)); }

  var EXAM = '八上 第三次月考（示例）';
  var META = EXAM + ' · 已更新 11-10 21:30';

  // 22 questions: 8 选择 / 6 填空 / 8 解答
  var TYPES = [];
  for (var i = 1; i <= 22; i++) TYPES.push(i <= 8 ? '选择' : i <= 14 ? '填空' : '解答');
  var FULL = TYPES.map(function (t) { return t === '解答' ? 12 : 6; });
  var Q = [];
  for (i = 1; i <= 22; i++) {
    var rate = Math.round((50 + R() * 44) * 10) / 10;
    Q.push({ id: i, type: TYPES[i - 1], full: FULL[i - 1], rate: rate, disc: Math.round((0.18 + (rate - 50) / 130) * 100) / 100 });
  }
  function q(id) { return Q[id - 1]; }

  var STATS = [
    ['参考', '88 人', '1班 44 · 2班 44'],
    ['平均', '71.4', '满分 100'],
    ['最高', '98', ''],
    ['及格率', '78%', '≥ 60 分'],
  ];
  var BANDS = [
    ['优秀', '≥ 85%', 30], ['良好', '70–85%', 24], ['及格', '60–70%', 15],
    ['待提高', '40–60%', 12], ['低分', '< 40%', 7],
  ];

  var WORST = Q.slice().sort(function (a, b) { return a.rate - b.rate; }).slice(0, 5);

  // 成绩明细热力矩阵：8 名学生 × 10 个代表题 + 当前总分
  var MIDS = [2, 4, 6, 9, 11, 13, 15, 17, 19, 21];
  var NAMES = []; for (i = 1; i <= 8; i++) NAMES.push('学生' + (i < 10 ? '0' : '') + i);
  var MCLS = ['1班', '2班', '1班', '2班', '1班', '2班', '1班', '2班'];
  var MREP = ['✓', '↻', '○', '✓', '↻', '○', '↻', '○'];
  var MAT = NAMES.map(function (_, s) {
    var row = MIDS.map(function (id) {
      var qq = q(id), base = qq.rate / 100 * qq.full;
      return Math.max(0, Math.min(qq.full, Math.round(base * (0.72 + R() * 0.5))));
    });
    row.total = row.reduce(function (a, b) { return a + b; }, 0);
    return { name: NAMES[s], cls: MCLS[s], rep: MREP[s], scores: row.slice(0, 10), total: row.total };
  });

  // 试题诊断列表（12 道代表题）
  var DIDS = [1, 2, 3, 5, 7, 9, 11, 13, 15, 17, 19, 21];
  var DIAG = DIDS.map(function (id) { return q(id); });
  var STEP_POOL = ['读题与条件', '列式与变形', '求解与化简', '检验与作答'];
  var MISS_POOL = ['符号方向判断错', '漏写单位或条件', '漏掉第二解', '移项符号错', '辅助线作法不规范'];

  function diagDetail(qq) {
    var n = 3 + (qq.id % 2);
    var steps = [], left = 100;
    for (var s = 0; s < n; s++) {
      var lose = s === n - 1 ? Math.max(4, left - ri(30, 55)) : ri(6, 22);
      left -= lose;
      steps.push({ name: STEP_POOL[(qq.id + s) % 4] + ' ' + (s + 1), lose: lose });
    }
    steps[steps.length - 1].lose = Math.max(4, 100 - steps.slice(0, -1).reduce(function (a, x) { return a + x.lose; }, 0) - ri(55, 80));
    var misses = [];
    for (s = 0; s < 2; s++) misses.push({ text: MISS_POOL[(qq.id + s * 2) % 5], cnt: ri(4, 14) });
    return { steps: steps, misses: misses };
  }

  // 错因分析
  var CAUSES = {
    top: [
      ['最普遍', '符号与数轴方向混淆', '18 人 · 主要失分在选择第 4、6 题与填空第 2 题'],
      ['最多人反复', '方程移项符号错', '本学期 3 场考试都出现，累计 26 人次'],
      ['跨场仍在犯', '辅助线作法不规范', '上次月考与本次都在解答题第 3 小问出现'],
    ],
    groups: [
      ['计算与化简', [
        ['符号方向判断错', '14 人', '题 4、9、15'],
        ['移项时漏变号', '11 人', '题 13、17'],
        ['漏写最终单位', '7 人', '题 11、19'],
      ]],
      ['审题与条件', [
        ['漏看“至少一个”条件', '9 人', '题 6、15'],
        ['把近似值当精确值', '6 人', '题 9、21'],
        ['未区分题设与结论', '5 人', '题 17、19'],
      ]],
    ],
  };

  // 课堂讲评大纲：18 道题卡，精讲 4 / 略讲 5 / 不讲 9
  var LESSON = [];
  var order = Q.slice().sort(function (a, b) { return a.rate - b.rate; });
  var picked = order.slice(0, 18).map(function (x) { return x.id; });
  var tiers = ['j', 'j', 'j', 'j'].concat(['l', 'l', 'l', 'l', 'l'], ['n', 'n', 'n', 'n', 'n', 'n', 'n', 'n', 'n']);
  var tnames = { j: '精讲', l: '略讲', n: '不讲' };
  picked.forEach(function (id, idx) {
    LESSON.push({ id: id, rate: q(id).rate, tier: tiers[idx], tname: tnames[tiers[idx]] });
  });

  // 试卷评价
  var PE_BAD = [
    ['第 15 题', '解答', '区分度过低，多数学生在同一步骤出错', 46.2, 1],
    ['第 9 题', '填空', '难度偏高，得分率仅 41%', 41.3, 1],
    ['第 19 题', '解答', '题干条件冗余，学生普遍漏读第二问', 52.8, 2],
  ];
  var PE_KEEP = [
    ['第 3 题', '选择', '区分度高，能分出层次', 88.6, 4],
    ['第 7 题', '选择', '全班 90% 做对，适合作为送分题保留', 90.2, 3],
    ['第 12 题', '填空', '步骤分布均匀，能定位到具体扣分点', 63.5, 3],
    ['第 21 题', '解答', '少数学生拿满分，可用于讲解完整规范过程', 38.9, 4],
  ];
  var PE_TAB = [3, 5, 7, 9, 12, 15, 17, 19].map(function (id) { return q(id); });
  var DIFF_NAME = ['', '偏易', '适中', '偏难', '很难'];

  return {
    EXAM: EXAM, META: META, Q: Q, q: q, STATS: STATS, BANDS: BANDS,
    WORST: WORST, MAT: MAT, MIDS: MIDS, DIAG: DIAG, diagDetail: diagDetail,
    CAUSES: CAUSES, LESSON: LESSON, PE_BAD: PE_BAD, PE_KEEP: PE_KEEP,
    PE_TAB: PE_TAB, DIFF_NAME: DIFF_NAME, FULL: FULL,
  };
})();
