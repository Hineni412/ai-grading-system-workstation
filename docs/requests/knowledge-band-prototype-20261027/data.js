// 合成示例数据：确定性伪随机生成，不来自真实学生、真实成绩或题库。
// 打开页面每次得到同一份数据，便于对照三种呈现方式。
window.PROTO = (() => {
  function rng(seed) {
    let a = seed >>> 0
    return () => {
      a = (a + 0x6D2B79F5) >>> 0
      let t = a
      t = Math.imul(t ^ (t >>> 15), t | 1)
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296
    }
  }
  const rand = rng(20261027)
  // 近正态扰动，幅度约 ±0.15。
  const noise = () => (rand() + rand() + rand() + rand() - 2) / 2

  const bands = [
    { key: 'excellent', label: '优秀', rule: '总分得分率 ≥85%' },
    { key: 'good', label: '良好', rule: '总分得分率 70%–85%' },
    { key: 'pass', label: '及格', rule: '总分得分率 60%–70%' },
    { key: 'weak', label: '待提高', rule: '总分得分率 40%–60%' },
    { key: 'low', label: '低分', rule: '总分得分率 <40%' },
  ]

  // 每行：题型名、卷面题号、本题满分、各分数段期望得分率（合成设定）。
  const types = [
    { id: 't1', name: '勾股定理求边长', numbers: '1、2、11', max: 14,
      cell: { excellent: .96, good: .88, pass: .78, weak: .38, low: .15 } },
    { id: 't2', name: '勾股定理的逆定理判断直角', numbers: '4、13', max: 8,
      cell: { excellent: .90, good: .78, pass: .68, weak: .40, low: .20 } },
    { id: 't3', name: '立体图形表面最短路径', numbers: '8、18', max: 10,
      cell: { excellent: .55, good: .45, pass: .45, weak: .38, low: .30 } },
    { id: 't4', name: '折叠问题中的勾股定理', numbers: '9、19', max: 10,
      cell: { excellent: .85, good: .60, pass: .42, weak: .18, low: .08 } },
    { id: 't5', name: '平方根与算术平方根', numbers: '3、12、14', max: 12,
      cell: { excellent: .97, good: .90, pass: .88, weak: .70, low: .45 } },
    { id: 't6', name: '立方根', numbers: '5、15', max: 6,
      cell: { excellent: .92, good: .85, pass: .52, weak: .42, low: .55 } },
    { id: 't7', name: '实数大小比较与估算', numbers: '6、16', max: 8,
      cell: { excellent: .90, good: .80, pass: .74, weak: .58, low: .40 } },
    { id: 't8', name: '数轴上表示无理数', numbers: '7、17', max: 8,
      cell: { excellent: .85, good: .70, pass: .58, weak: .35, low: .20 } },
    { id: 't9', name: '二次根式化简', numbers: '10、20', max: 10,
      cell: { excellent: .65, good: .55, pass: .50, weak: .40, low: .32 } },
    { id: 't10', name: '二次根式混合运算', numbers: '21、22', max: 14,
      cell: { excellent: .90, good: .72, pass: .58, weak: .25, low: .10 } },
  ]

  // 各分数段人数（合成）：每段 ≥4 人；<3 人的格子仍按“人数少”规则处理。
  const bandSizes = { excellent: 9, good: 14, pass: 11, weak: 10, low: 6 }
  const students = []
  for (const band of bands) {
    for (let i = 0; i < bandSizes[band.key]; i++) {
      const index = students.length + 1
      const scores = {}
      for (const t of types) {
        const rate = Math.min(1, Math.max(0, t.cell[band.key] + noise()))
        scores[t.id] = Math.round(rate * t.max)
      }
      students.push({ id: index, name: `学生${String(index).padStart(2, '0')}`, band: band.key, scores })
    }
  }
  const full = types.reduce((sum, t) => sum + t.max, 0)
  for (const s of students) {
    s.totalRate = types.reduce((sum, t) => sum + s.scores[t.id], 0) / full
  }

  return {
    exam: '八上第一、二章单元测验（合成）',
    className: '八（2）班',
    bands,
    types,
    students,
    full,
  }
})()
