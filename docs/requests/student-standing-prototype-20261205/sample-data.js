const DEMO = (() => {
  const exams = [
    ['第2周', 100, 91], ['第3周', 100, 92], ['第4周', 100, 90],
    ['第7周月考', 120, 92], ['第9周期中', 120, 91], ['第10周', 100, 89], ['第14周', 100, 91],
  ].map(([name, full, participants], index) => ({ id: index + 1, name, full, participants }))

  const chapters = [
    { name: '勾股定理', titles: [
      '由等长等距条件列出勾股方程并求线段长度', '作辅助线转化后用勾股定理求边', '判定直角后求高与面积',
      '立体表面展开求最短路径', '利用三边与面积关系求值', '用勾股定理求未知边长',
      '从网格读出两点间距离', '由勾股数构造直角三角形', '比较两条路径的长度',
      '由边长判断三角形形状', '折叠问题中构造直角三角形',
    ] },
    { name: '实数', titles: [
      '辨析同类二次根式', '数轴上构造与定位无理数', '比较实数大小',
      '求二次根式有意义的条件', '估算无理数的范围', '平方根与算术平方根辨析',
      '实数的分类与表示', '求立方根', '混合运算中的化简',
      '根据数轴确定实数的符号', '利用平方关系求值', '将根式写成最简形式',
    ] },
    { name: '位置与坐标', titles: [
      '判断点所在的象限', '由点在象限或轴上的位置求参数', '网格作图与面积综合',
      '求平移后的点坐标', '求轴对称点的坐标', '表示折线路径的转折点',
      '在平面直角坐标系中描点', '由坐标求点到坐标轴的距离',
    ] },
    { name: '一次函数', titles: [
      '识别一次函数并由定义求参数', '读图分析实际过程', '利用函数图象求交点和取值范围',
      '判断图象是否表示函数', '用待定系数法求一次函数表达式', '根据分段计费描述建立函数',
      '由增减性和图象位置确定参数', '读行程图象求速度或相距', '由函数图象求方程的解',
      '由平移后的图象求表达式', '比较两个一次函数的取值', '根据表格建立一次函数关系',
      '利用交点比较两种方案', '用图象求不等式的解集', '从图象读出截距', '描绘一次函数的图象',
    ] },
    { name: '二元一次方程组', titles: [
      '消元法解二元一次方程组', '由方程组整体求值或求参数', '列二元一次方程组解决实际问题',
      '用图象解释方程组的解', '检验一组数是否为方程组的解',
      '由方程组的解反求系数', '用代入法解方程组', '用等量关系列方程组',
    ] },
  ].map((chapter, index) => ({ ...chapter, id: index + 1, label: `第${'一二三四五'[index]}章` }))

  const tiers = {
    weak: '明显薄弱', unsteady: '还不稳', stable: '较稳定', insufficient: '证据不足',
  }

  function attempt(exam, position, score) {
    if (typeof position === 'string') return { ...exam, status: position }
    const rank = Math.round(exam.participants * (1 - position / 100) + 0.5)
    const percentile = (exam.participants - rank + 0.5) / exam.participants * 100
    return { ...exam, status: 'taken', score, rank, percentile }
  }

  function itemsFor(groups) {
    return groups.flatMap((counts, chapterIndex) => {
      const chapter = chapters[chapterIndex]
      let catalogIndex = 0
      return Object.keys(tiers).flatMap((tier, tierIndex) => Array.from({ length: counts[tierIndex] }, (_, itemIndex) => {
        const title = chapter.titles[catalogIndex++]
        const base = [[37, 34, 43, 30, 38][chapterIndex], 56, 82, 63][tierIndex]
        const mastery = base + itemIndex * (tierIndex === 0 ? 3 : 2)
        const observations = tier === 'insufficient' ? 1 : 4 + (itemIndex + chapterIndex) % 5
        const correct = Math.round(observations * mastery / 100)
        return { id: `${chapter.id}-${catalogIndex}`, chapter: chapter.id, title, tier, mastery, observations, correct }
      }))
    })
  }

  const fixture = [
    ['steady', '周予安', 'S8011', '9', [84, 90, 88, 94, 87, 83, 88], [83, 87, 86, 112, 98, 84, 89], 0,
      [[0,0,5,1], [0,0,4,1], [0,0,3,0], [0,0,5,1], [0,0,3,0]]],
    ['watch', '陈望舒', 'S8020', '10', [58, 69, 79, 76, 82, 85, 91], [68, 75, 78, 92, 103, 86, 92], 2,
      [[0,1,4,1], [0,0,5,0], [0,1,2,0], [0,2,5,2], [0,1,3,0]]],
    ['single', '叶星澄', 'S8024', '9', [75, 80, 82, 79, 65, 'absent', 49], [77, 82, 79, 96, 80, null, 68], 3,
      [[0,0,5,1], [0,0,5,1], [0,0,3,0], [0,2,7,1], [1,1,3,1]]],
    ['focus', '许知行', 'S8037', '10', [81, 72, 83, 75, 59, 'absent', 28], [81, 77, 84, 94, 73, null, 51], 5,
      [[4,3,2,1], [3,2,5,1], [3,2,2,0], [7,7,1,0], [1,2,3,1]]],
    ['uncertain', '梁一禾', 'S8045', '9', [57, 'missing', 64, 'absent', 61, 'absent', 60], [66, null, 71, null, 74, null, 73], null,
      [[0,0,0,1], [0,0,0,2], [0,0,0,0], [0,0,0,2], [0,0,0,1]]],
    ['mixed', '方以宁', 'S8054', '10', [43, 49, 56, 51, 52, 62, 73], [57, 62, 69, 72, 69, 75, 82], 2,
      [[1,0,3,1], [0,1,3,1], [0,0,2,0], [2,2,4,1], [0,0,2,0]]],
    ['steady-low', '唐清和', 'S8062', '9', [33, 43, 50, 37, 51, 48, 55], [53, 60, 65, 64, 70, 68, 71], 1,
      [[0,0,2,0], [0,0,4,0], [0,0,1,1], [0,0,4,0], [0,0,2,1]]],
    ['unobserved', '沈乐遥', 'S8080', '10', ['missing', 'missing', 'absent', 'missing', 'absent', 'missing', 51], [null, null, null, null, null, null, 69], null, []],
  ]

  const students = fixture.map(([id, name, code, classId, positions, scores, stuck, groups]) => ({
    id, name, code, classId, stuck,
    attempts: exams.map((exam, index) => attempt(exam, positions[index], scores[index])),
    items: itemsFor(groups),
  }))

  function countsFor(items) {
    const counts = { weak: 0, unsteady: 0, stable: 0, insufficient: 0 }
    for (const item of items) counts[item.tier] += 1
    return counts
  }

  function standing(attempts) {
    const values = attempts.filter(exam => exam.status === 'taken').map(exam => exam.percentile)
    if (values.length < 2) return null
    const avg = values.reduce((sum, value) => sum + value, 0) / values.length
    const trend = values.at(-1) - (avg * values.length - values.at(-1)) / (values.length - 1)
    const swing = Math.max(...values) - Math.min(...values)
    const rank = Math.round(91 * (1 - avg / 100) + 0.5)
    const ratio = rank / 91
    const tier = ratio <= 0.2 ? '培优' : ratio <= 0.5 ? '中上' : ratio <= 0.8 ? '中下' : '辅导'
    return { avg, trend, swing, rank, tier }
  }

  return { students, exams, chapters, tiers, countsFor, standing }
})()
