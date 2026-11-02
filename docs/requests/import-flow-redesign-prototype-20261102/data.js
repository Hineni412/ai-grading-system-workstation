/* 合成数据：全部为虚构的示例考试、题目和学生，不对应真实数据。 */
window.DATA = (function () {
  var exam = {
    name: '八年级数学期中模拟（示例）',
    volume: '八年级上册',
    date: '2026-10-29',
    kind: '已有成绩导入'
  };

  var source = {
    paper: '示例-期中模拟试卷.docx',
    answer: '示例-期中模拟答案与解析.docx',
    total: 20,
    mapped: 20,
    filters: [
      { key: 'all', label: '全部', count: 20 },
      { key: 'check', label: '需核对', count: 1 },
      { key: 'error', label: '入库异常', count: 0 },
      { key: 'banked', label: '题库已有', count: 1 }
    ]
  };

  var questions = [
    { n: 1, type: '选择题', stem: '在平面直角坐标系中，点 P(−2, a²+1) 所在的象限是', answer: 'B' },
    { n: 2, type: '选择题', stem: '下列各组线段能构成直角三角形的是', answer: 'C' },
    { n: 3, type: '选择题', stem: '计算 √12 − √3 的结果是', answer: 'A' },
    { n: 4, type: '选择题', stem: '一次函数 y = 2x − 3 的图象不经过的象限是', answer: 'B' },
    { n: 5, type: '选择题', stem: '下列运算正确的是：a²·a³ = a⁵；(a²)³ = a⁶；a⁸÷a⁴ = a²；(ab)² = ab²', answer: 'D' },
    { n: 6, type: '选择题', stem: '若等腰三角形的两边长分别为 4 和 9，则第三边长为', answer: 'B' },
    { n: 7, type: '选择题', stem: '分式 (x − 1)/(x + 2) 有意义的条件是', answer: 'A' },
    { n: 8, type: '选择题', stem: '将直线 y = 3x 向上平移 2 个单位长度，所得直线的解析式为', answer: 'C' },
    { n: 9, type: '选择题', stem: '在 △ABC 中，∠B = 90°，AB = 6，BC = 8，则 AC 的长为', answer: 'D' },
    { n: 10, type: '选择题', stem: '某班 40 名学生跳绳成绩的中位数落在的组别是', answer: 'B' },
    { n: 11, type: '填空题', stem: '分解因式：x² − 9 = ______', answer: '(x+3)(x−3)' },
    { n: 12, type: '填空题', stem: '若 √(a−1) + (b+2)² = 0，则 a + b = ______', answer: '−1' },
    { n: 13, type: '填空题', stem: '一次函数 y = kx + b 的图象经过点 (1, 3) 和 (−1, −1)，则 k = ______', answer: '2' },
    { n: 14, type: '解答题', stem: '(1) 计算：√12 − √3 × √2；(2) 计算：(√5 + 2)(√5 − 2)；(3) 解方程：x² − 5x + 6 = 0。', answer: '(1) 2√3 − √6  (2) 1  (3) x₁ = 2，x₂ = 3' },
    { n: 15, type: '解答题', stem: '先化简，再求值：(a + 2)² − a(a − 4)，其中 a = −1。', answer: '原式 = a² + 4a + 4 − a² + 4a = 8a + 4。当 a = −1 时，原式 = −4。' },
    { n: 16, type: '解答题', stem: '某校八年级抽取 50 名学生进行一分钟跳绳测试，成绩统计如下：(1) 补全频数分布表；(2) 求中位数所在组别；(3) 估算全年级优秀率；(4) 写一条结论建议。', answer: '(1) 略  (2) 160–180 组  (3) 约 24%  (4) 略' },
    { n: 17, type: '解答题', stem: '如图，在平行四边形 ABCD 中，E、F 分别为 AD、BC 的中点，求证：BE = DF。', answer: '由 ABCD 为平行四边形得 AD ∥= BC；又 E、F 为中点，故 DE ∥= BF，四边形 BEDF 为平行四边形，所以 BE = DF。' },
    { n: 18, type: '解答题', stem: '甲、乙两地相距 240 km，轿车与货车同时从甲地出发开往乙地，轿车比货车早到 1 小时，已知轿车速度是货车的 1.2 倍，求两车速度。', answer: '设货车速度为 x km/h，则 240/x − 240/(1.2x) = 1，解得 x = 40，轿车 48 km/h。' },
    { n: 19, type: '解答题', stem: '已知一次函数 y = x + 1 与反比例函数 y = k/x 的图象交于 A(2, m)、B 两点，求 k、m 及 B 点坐标。', answer: '由 A 在直线上得 m = 3；代入反比例函数得 k = 6；联立解得 B(−3, −2)。' },
    { n: 20, type: '解答题', stem: '在 △ABC 中，AB = AC，D 为 BC 上一点，DE ⊥ AB 于 E，DF ⊥ AC 于 F。(1) 探究 DE + DF 与腰上高的关系；(2) 若 AB = 10，BC = 12，求 DE + DF 的值。', answer: '(1) DE + DF 等于腰上的高  (2) 由面积法得 DE + DF = 9.6。' }
  ];

  var qopts = {
    1: ['A. 第一象限', 'B. 第二象限', 'C. 第三象限', 'D. 第四象限'],
    2: ['A. 2、3、4', 'B. 4、5、6', 'C. 6、8、10', 'D. 5、11、12'],
    3: ['A. √3', 'B. 3', 'C. √6', 'D. 3√3'],
    4: ['A. 第一象限', 'B. 第二象限', 'C. 第三象限', 'D. 第四象限'],
    6: ['A. 4', 'B. 9', 'C. 4 或 9', 'D. 13'],
    7: ['A. x ≠ −2', 'B. x ≠ 1', 'C. x ≠ 2', 'D. x > −2'],
    8: ['A. y = 3x − 2', 'B. y = 3(x + 2)', 'C. y = 3x + 2', 'D. y = x + 2'],
    9: ['A. 7', 'B. 9', 'C. √10', 'D. 10'],
    10: ['A. 140–150', 'B. 150–160', 'C. 160–170', 'D. 170–180']
  };
  questions.forEach(function (q) { q.opts = qopts[q.n] || null; });

  /* 满分与成绩表列对应；full 为 null 表示满分待填写。 */
  var scoreMap = {
    full: { 1:3, 2:3, 3:3, 4:3, 5:3, 6:3, 7:3, 8:3, 9:3, 10:3, 11:3, 12:3, 13:3, 14:12, 15:6, 16:7, 17:8, 18:8, 19:10, 20:10 },
    cols: { 14: ['14(1)', '14(2)', '14(3)'], 16: ['16', '16(1)', '16(2)', '16(3)', '16(4)'] },
    seen: { 1:3, 2:3, 3:3, 4:3, 5:3, 6:3, 7:3, 8:3, 9:3, 10:3, 11:3, 12:3, 13:3, 15:6, 17:8, 18:8, 20:10 },
    seenSub14: [4, 4, 4],
    sub16full: [2, 2, 2, 1],
    sub16seen: [2, 2, 2, 1],
    seen16Whole: 7,
    seen19: 10
  };

  /* 名册：91 名虚构学生，9 班 45 人、10 班 46 人。 */
  var roster = [];
  var names9 = ['王子涵','李明轩','张雨欣','刘子墨','杨晨曦','黄梓萱','赵一诺','周浩然','吴欣怡','徐俊杰','孙雅婷','胡博文','朱嘉琪','高子轩','林诗涵','何宇航','郭雨桐','马天佑','罗佳琪','梁文博','宋欣妍','郑皓宇','谢思琪','韩子豪','唐雨薇','冯浩宇','于梦琪','董天佑','萧雨泽','程欣怡','曹皓轩','袁梦洁','邓子涵','许诺','傅浩然','沈雨欣','曾梓豪','彭思远','吕佳琪','苏皓宇','卢欣怡','蒋子涵','蔡雨桐','贾浩然','丁梦琪','樊子涵'];
  var names10 = ['李明轩','魏子轩','薛雨欣','闫浩然','段梦琪','雷子涵','侯雨桐','龙浩然','史佳琪','陶欣怡','贺子豪','毛雨薇','钟皓宇','姜思琪','崔子涵','任雨欣','陆浩然','廖梦琪','姚子轩','方雨桐','金浩然','邱佳琪','夏欣怡','谭子豪','韦雨薇','邹皓宇','熊子涵','孟雨欣','秦浩然','白梦琪','尹子轩','覃雨桐','常浩然','武佳琪','乔欣怡','赖子豪','龚雨薇','文皓宇','庞思琪','殷浩然','施梦琪','刘欣然','洪子轩','兰雨欣','文佳琪','毛子涵'];
  names9.forEach(function (n, i) { roster.push({ name: n, cls: '9 班', sid: '2409' + String(i + 1).padStart(2, '0') }); });
  names10.forEach(function (n, i) { roster.push({ name: n, cls: '10 班', sid: '2410' + String(i + 1).padStart(2, '0') }); });

  var scoreFile = {
    name: '示例-八年级数学小题得分明细.xlsx',
    sheets: [{ name: '数学', kind: '小题得分明细', rows: 91, cls: '全部班级 · 按表内班级' }],
    ignoredCols: ['排名']
  };

  var analysis = {
    idle: { scope: 20, volume: '八年级上册', reuse: 1, note: '点击开始后先查看费用预估，确认后才发送模型请求' },
    running: { done: 12, total: 20, pct: 60, detail: '正在分析第 13–16 题…', stages: ['分析题目', '保存入库资料'] },
    done: { passed: 20, stored: 20, reused: 1, pending: 0, text: '判定依据已生成' },
    blocked: {
      records: '20/20', tags: '19/20', materials: '18/20',
      problems: ['第 14 题', '第 19 题'],
      cta: '继续保存入库资料',
      note: '复用已保存的分析，无需再次调用模型'
    }
  };

  var importData = {
    matchedPending: 84,
    matchedReady: 86,
    noScore: [
      { name: '丁梦琪', cls: '9 班', reason: '缺考' },
      { name: '樊子涵', cls: '9 班', reason: '缺考' },
      { name: '殷浩然', cls: '10 班', reason: '未扫' },
      { name: '施梦琪', cls: '10 班', reason: '成绩表中未找到' },
      { name: '洪子轩', cls: '10 班', reason: '成绩表中未找到' }
    ],
    unresolved: [
      {
        label: '李明轩 · 9 班 · 存在同名学生，请选择',
        src: '数学 · 第 23 行',
        candidates: [
          { name: '李明轩', cls: '9 班', sid: '240912' },
          { name: '李明轩', cls: '10 班', sid: '241007' }
        ]
      },
      {
        label: '陈思 · 未填写班级 · 名册中未找到对应学生',
        src: '数学 · 第 88 行',
        candidates: []
      }
    ],
    handled: 0,
    reimport: {
      last: '86 名学生 · 2026-11-01 22:28',
      changes: [
        { name: '王子涵', q: '第 17 题', from: 6, to: 8, tag: '' },
        { name: '赵一诺', q: '第 14(2) 题', from: 2, to: 3, tag: '' },
        { name: '刘欣然', q: '第 9 题', from: 0, to: 3, tag: '导入后教师改过' }
      ],
      checkbox: '覆盖上次导入的 86 名学生成绩'
    },
    doneText: '已导入 86 名学生、1,720 个评分项，另有 5 人无有效成绩。',
    doneTime: '2026-11-02'
  };

  return {
    exam: exam, source: source, questions: questions, scoreMap: scoreMap,
    roster: roster, scoreFile: scoreFile, analysis: analysis, imp: importData
  };
})();
