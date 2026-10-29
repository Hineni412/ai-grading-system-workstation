// 合成数据：学生、考试与档位均为伪随机生成，不对应任何真实学生或考试。
// 章节、小节名取自北师大版（2024）八年级上册目录；“题型”名借用该册知识点标签。
window.PROTO = (() => {
  let seed = 20261028
  const rnd = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648
  const pick = list => list[Math.floor(rnd() * list.length)]
  const sigmoid = x => 1 / (1 + Math.exp(-x))

  const volume = '八年级上册'
  const exams = [
    { id: 'e1', name: '9月月考' },
    { id: 'e2', name: '第一章单元测验' },
    { id: 'e3', name: '第二章单元测验' },
    { id: 'e4', name: '期中模拟' },
  ]

  const sec = (id, code, label, types) => ({ id, code, label, types })
  const chapters = [
    { id: 'c1', label: '第一章 勾股定理', learned: true, sections: [
      sec('c1s1', '1.1', '探索勾股定理', ['用勾股定理解三角形', '以直角三角形三边为边长的图形面积', '以弦图为背景的计算题', '用勾股定理构造图形解决问题']),
      sec('c1s2', '1.2', '一定是直角三角形吗', ['判断三边能否构成直角三角形', '在网格中判断直角三角形', '利用勾股定理的逆定理求解', '勾股定理逆定理的拓展问题']),
      sec('c1s3', '1.3', '勾股定理的应用', ['勾股定理与网格问题', '勾股定理与折叠问题', '求梯子滑落高度(勾股定理的应用)', '求最短路径(勾股定理的应用)', '判断汽车是否超速(勾股定理的应用)']),
      sec('c1s4', '1.☆', '问题解决策略：反思', []),
    ] },
    { id: 'c2', label: '第二章 实数', learned: true, sections: [
      sec('c2s1', '2.1', '认识实数', ['无理数', '无理数的大小估算', '实数与数轴', '实数的大小比较']),
      sec('c2s2', '2.2', '平方根与立方根', ['求一个数的算术平方根', '利用算术平方根的非负性解题', '求一个数的平方根', '利用平方根解方程', '求一个数的立方根']),
      sec('c2s3', '2.3', '二次根式', ['二次根式有意义的条件', '利用二次根式的性质化简', '二次根式的乘除混合运算', '化为最简二次根式', '分母有理化']),
    ] },
    { id: 'c3', label: '第三章 位置与坐标', learned: true, sections: [
      sec('c3s1', '3.1', '确定位置', ['用有序数对表示位置', '用方向角和距离确定物体的位置']),
      sec('c3s2', '3.2', '平面直角坐标系', ['写出直角坐标系中点的坐标', '判断点所在的象限', '已知两点坐标求两点距离', '点坐标规律探索', '中点坐标']),
      sec('c3s3', '3.3', '轴对称与坐标变化', ['坐标系中的对称', '坐标与图形变化——轴对称', '坐标系中的动点问题（不含函数）']),
    ] },
    { id: 'c4', label: '第四章 一次函数', learned: false, sections: [
      sec('c4s1', '4.1', '函数', ['函数的概念', '求自变量的取值范围', '函数的三种表示方法', '从函数的图象获取信息']),
      sec('c4s2', '4.2', '认识一次函数', ['正比例函数的定义', '识别一次函数', '列一次函数解析式并求值']),
      sec('c4s3', '4.3', '一次函数的图象', ['正比例函数的性质', '判断一次函数的图象', '一次函数图象与坐标轴的交点问题', '判断一次函数的增减性', '一次函数的规律探究问题']),
      sec('c4s4', '4.4', '一次函数的应用', ['分配方案问题(一次函数的实际应用)', '最大利润问题(一次函数的实际应用)', '行程问题(一次函数的实际应用)', '一次函数与几何综合']),
    ] },
    { id: 'c5', label: '第五章 二元一次方程组', learned: false, sections: [
      sec('c5s1', '5.1', '认识二元一次方程组', ['二元一次方程组的解', '根据实际问题列二元一次方程组']),
      sec('c5s2', '5.2', '二元一次方程组的解法', ['代入消元法', '加减消元法', '二元一次方程组的特殊解法', '构造二元一次方程组求解']),
      sec('c5s3', '5.3', '二元一次方程组的应用', ['方案问题(二元一次方程组的应用)', '行程问题(二元一次方程组的应用)', '数字问题(二元一次方程组的应用)', '几何问题(二元一次方程组的应用)']),
      sec('c5s4', '5.4', '二元一次方程与一次函数', ['两直线的交点与二元一次方程组的解', '图象法解二元一次方程组']),
      sec('c5s5', '5.5', '三元一次方程组', ['三元一次方程组的定义及解', '三元一次方程组的应用']),
      sec('c5s6', '5.☆', '问题解决策略：逐步确定', []),
    ] },
    { id: 'c6', label: '第六章 数据的分析', learned: false, sections: [
      sec('c6s1', '6.1', '平均数与方差', ['求一组数据的平均数', '运用平均数做决策', '求加权平均数', '求方差', '根据方差判断稳定性']),
      sec('c6s2', '6.2', '中位数与箱线图', ['求中位数', '求四分位数', '画箱线图']),
      sec('c6s3', '6.3', '哪个团队收益大', ['根据要求选择合适的统计量', '利用合适的统计量做决策']),
    ] },
    { id: 'c7', label: '第七章 证明', learned: false, sections: [
      sec('c7s1', '7.1', '为什么要证明', ['观察与实验', '归纳与类比', '猜想与证明']),
      sec('c7s2', '7.2', '认识证明', ['判断命题真假', '举反例', '定理与证明', '写出一个命题的已知、求证及证明过程']),
      sec('c7s3', '7.3', '平行线的证明', ['同位角相等两直线平行', '内错角相等两直线平行', '两直线平行同位角相等', '根据平行线判定与性质证明']),
    ] },
  ]

  const types = []
  for (const ch of chapters) for (const s of ch.sections) for (const name of s.types) {
    const t = { id: `${s.id}t${types.length}`, name, sectionId: s.id, chapterId: ch.id, learned: ch.learned, diff: (rnd() - 0.5) * 2.4 }
    s.typeIds = s.typeIds || []
    s.typeIds.push(t.id)
    types.push(t)
  }

  const surnames = '王李张刘陈杨赵黄周吴徐孙胡朱高林何郭马罗梁宋郑谢韩唐冯于董萧程曹袁邓许傅沈曾彭吕苏卢蒋蔡贾丁魏薛叶阎余潘杜戴夏钟汪田任姜范方石姚谭廖邹熊金陆郝孔白崔康毛邱秦江史顾侯邵孟龙万段雷钱汤尹黎易常武乔贺赖龚文'.split('')
  const given = '子涵 雨桐 浩然 梓轩 思远 欣怡 宇航 诗涵 俊熙 若曦 嘉怡 一诺 明轩 语嫣 博文 佳琪 天佑 心怡 奕辰 可欣 泽宇 静怡 晨阳 雅琳 皓轩 梦瑶 子墨 婉清 承泽 安然 景行 书瑶 沐宸 若彤 家豪 晓彤 志远 慧敏 立诚 雅雯 睿哲 念慈 君浩 采薇'.split(' ')
  const students = []
  const used = new Set()
  for (let i = 0; i < 91; i += 1) {
    const inNine = i < 45
    const cls = inNine ? '9班' : '10班'
    const code = inNine ? `202509${String(i + 1).padStart(2, '0')}` : `202510${String(i - 44).padStart(2, '0')}`
    let name
    do { name = pick(surnames) + pick(given) } while (used.has(name))
    used.add(name)
    const gauss = (rnd() + rnd() + rnd() + rnd() - 2) / 2
    const noScore = i === 23 || i === 71
    const score = noScore ? null : Math.min(0.98, Math.max(0.2, 0.68 + gauss * 0.15 + (rnd() - 0.5) * 0.1))
    const ability = score == null ? -0.2 : (score - 0.68) / 0.15
    const tiers = {}
    const weakTarget = score == null ? 3 + Math.floor(rnd() * 5)
      : score >= 0.85 ? Math.floor(rnd() * 2)
      : score >= 0.7 ? Math.floor(rnd() * 4)
      : score >= 0.55 ? 2 + Math.floor(rnd() * 4)
      : 4 + Math.floor(rnd() * 6)
    const unsteadyTarget = Math.round(weakTarget * (1 + rnd() * 0.5) + 1 + rnd() * 2)
    const learnedTypes = types.filter(t => t.learned)
    const aff = {}
    for (const t of learnedTypes) if (!(t.sectionId in aff)) aff[t.sectionId] = (rnd() - 0.5) * 2.6
    const insuff = new Set()
    const cand = []
    for (const t of learnedTypes) {
      if (rnd() < 0.05) continue
      if (rnd() < 0.08) { insuff.add(t.id); continue }
      cand.push({ id: t.id, q: sigmoid(ability * 0.35 - t.diff * 0.5 + aff[t.sectionId] + (rnd() - 0.5) * 1.6) })
    }
    cand.sort((a, b) => a.q - b.q)
    cand.forEach((c, i) => { tiers[c.id] = i < weakTarget ? 'weak' : i < weakTarget + unsteadyTarget ? 'unsteady' : 'stable' })
    for (const id of insuff) tiers[id] = 'insufficient'
    const examWrong = {}
    for (const e of exams) {
      const base = score == null ? 4 : (1 - score) * 8
      examWrong[e.id] = Math.max(0, Math.round(base + (rnd() - 0.5) * 4))
    }
    students.push({ id: `s${i + 1}`, name, cls, code, score, ability, tiers, examWrong })
  }

  return { volume, exams, chapters, types, students }
})()
