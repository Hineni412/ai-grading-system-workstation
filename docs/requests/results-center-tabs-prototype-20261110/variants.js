// variants.js — the three placement proposals. Same colours; only navigation differs.
window.PROTO = window.PROTO || {};
PROTO.variants = {
  A: { key: 'A', name: '平铺六个标签', tabs: ['overview', 'details', 'analysis', 'causes', 'lesson', 'paper'] },
  B: { key: 'B', name: '分三组，两级标签', tabs: ['overview', 'details', 'analysis', 'causes', 'lesson', 'paper'],
       groups: { scores: ['overview', 'details'], analysis: ['analysis', 'causes', 'paper'], lesson: ['lesson'] } },
  C: { key: 'C', name: '只加讲评；试卷评价留在教研提升', tabs: ['overview', 'details', 'analysis', 'causes', 'lesson'], research: true },
};

PROTO.tabMeta = {
  overview: { label: '成绩总览', icon: 'layout-dashboard' },
  details: { label: '成绩明细', icon: 'table-2' },
  analysis: { label: '试题诊断', icon: 'list-checks' },
  causes: { label: '错因分析', icon: 'layers' },
  lesson: { label: '课堂讲评', icon: 'presentation' },
  paper: { label: '试卷评价', icon: 'clipboard-check' },
};

// Variant B first-level tabs.
PROTO.l1 = {
  scores:   { label: '学生成绩', icon: 'table-2' },
  analysis: { label: '题目分析', icon: 'list-checks' },
  lesson:   { label: '课堂讲评', icon: 'presentation' },
};
PROTO.groupOf = function (tab) {
  return tab === 'overview' || tab === 'details' ? 'scores'
    : tab === 'lesson' ? 'lesson' : 'analysis';
};

PROTO.notes = {
  A: [
    '讲评成为第 5 个标签（现在：试题诊断工具栏里的小按钮）。',
    '试卷评价成为第 6 个标签，跟随左侧“当前考试”（现在：教研提升页，自带考试下拉）。',
    '侧栏去掉“教研提升”；“教学分析”组只剩“知识与训练”。',
    '一场考试的全部结果都在成绩中心；标签数量是三个方案中最多的。',
  ],
  B: [
    '第一级只有 3 个标签：学生成绩、题目分析、课堂讲评。',
    '试卷评价归入“题目分析”，与试题诊断、错因分析并列。',
    '侧栏去掉“教研提升”。',
    '从“成绩明细”到“错因分析”要点两次；现在点一次。',
  ],
  C: [
    '讲评成为第 5 个标签。',
    '“教研提升”保留在侧栏；试卷评价去掉考试下拉，改为跟随“当前考试”。',
    '成绩总览加一个通往试卷评价的链接。',
    '给尚未实现的“独立命题训练”留出位置；侧栏项数不变。',
  ],
};

// 入口对照：本方案列按当前方案取值。
PROTO.matrix = [
  ['课堂讲评', '成绩中心 → 试题诊断 → “编排讲评”按钮',
    { A: '成绩中心 → 课堂讲评', B: '成绩中心 → 课堂讲评', C: '成绩中心 → 课堂讲评' }],
  ['试卷评价', '侧栏 教研提升；或工作台“试卷评价”按钮',
    { A: '成绩中心 → 试卷评价', B: '成绩中心 → 题目分析 → 试卷评价', C: '侧栏 教研提升（跟随当前考试）' }],
  ['读个人报告', '成绩明细里学生名旁的小图标',
    { A: '不变（本原型不涉及）', B: '不变（本原型不涉及）', C: '不变（本原型不涉及）' }],
];
