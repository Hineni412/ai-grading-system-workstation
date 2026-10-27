// 合成数据：错因分析重设计原型。全部虚构，确定性随机，无真实学生。
window.CAUSE_DATA = (() => {
  let seed = 20261027
  const rand = () => {
    seed |= 0; seed = seed + 0x6D2B79F5 | 0
    let t = Math.imul(seed ^ seed >>> 15, 1 | seed)
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t
    return ((t ^ t >>> 14) >>> 0) / 4294967296
  }
  const pick = (arr, n, from = 0) => arr.slice(from, from + n)
  const shuffled = (arr) => {
    const a = [...arr]
    for (let i = a.length - 1; i > 0; i--) {
      const j = Math.floor(rand() * (i + 1));[a[i], a[j]] = [a[j], a[i]]
    }
    return a
  }

  const CLASS_A = '八（1）班'
  const CLASS_B = '八（2）班'
  const students = Array.from({ length: 88 }, (_, i) => ({
    id: i + 1,
    name: `学生${String(i + 1).padStart(2, '0')}`,
    cls: i < 46 ? CLASS_A : CLASS_B,
  }))

  const questions = [
    ...Array.from({ length: 11 }, (_, i) => `Q${i + 1}`),
    'Q12(P1)', 'Q12(P2)', 'Q12(P3)', 'Q12(P4)',
    ...Array.from({ length: 8 }, (_, i) => `Q14(P${i + 1})`),
    'Q17',
  ]

  const EARLIER_EXAMS = ['第二周测验（合成）', '第三周测验（合成）']

  // 主题定义：大类固定五类；qs 给出本题各小问人数；repeat=本场反复人数；
  // earlier=该主题此前也出现过的考试；earlierN=其中也在本场出现的人数（跨场反复）。
  const themeDefs = [
    { id: 't01', cat: '计算与化简', name: '根式化简不到位', repeat: 2, earlier: [],
      qs: [['Q12(P3)', 7], ['Q14(P4)', 5]],
      origs: ['根式化简方法错误', '根式化简变形错误', '未化为最简二次根式', '有理化后未约分到最简', '分母有理化后未约分到最简'] },
    { id: 't02', cat: '计算与化简', name: '同类根式合并出错', repeat: 8,
      earlier: [{ exam: '第三周测验（合成）', qid: 'Q21', n: 4, extra: 3 }],
      qs: [['Q14(P1)', 18], ['Q14(P7)', 16], ['Q14(P4)', 10], ['Q14(P6)', 6], ['Q14(P2)', 2], ['Q14(P5)', 1]],
      origs: ['同类根式合并结果错误', '未化简根式直接对被开方数加减'] },
    { id: 't03', cat: '计算与化简', name: '完全平方展开出错', repeat: 0, earlier: [],
      qs: [['Q17', 14]],
      origs: ['完全平方展开错误', '完全平方展开漏交叉项或符号错', '(√3−1)²展开漏−2√3项'] },
    { id: 't04', cat: '计算与化简', name: '除法转乘法取倒数出错', repeat: 2, earlier: [],
      qs: [['Q14(P7)', 6], ['Q14(P8)', 8]],
      origs: ['除法转乘法未取倒数', '除法转化为乘法时倒数转化错误'] },
    { id: 't05', cat: '计算与化简', name: '去括号与符号出错', repeat: 3, earlier: [],
      qs: [['Q17', 9], ['Q14(P8)', 5]],
      origs: ['去括号合并漏项或符号错', '去括号合并符号错误', '最终两项间符号写错'] },
    { id: 't06', cat: '计算与化简', name: '乘积项化简出错', repeat: 4,
      earlier: [{ exam: '第二周测验（合成）', qid: 'Q19', n: 2, extra: 2 }],
      qs: [['Q14(P8)', 14], ['Q14(P3)', 12], ['Q14(P7)', 4]],
      origs: ['乘积项化简错误', '约分或根式相乘计算错误导致保留根号'] },
    { id: 't07', cat: '概念理解', name: '多层开方只开一次', repeat: 0,
      earlier: [{ exam: '第二周测验（合成）', qid: 'Q9', n: 2, extra: 1 },
                { exam: '第三周测验（合成）', qid: 'Q7', n: 2, extra: 2 }],
      qs: [['Q9', 32]],
      origs: ['两层开方只做一次', '两次开方只求了一次'] },
    { id: 't08', cat: '概念理解', name: '平方根与算术平方根混淆', repeat: 3, earlier: [],
      qs: [['Q7', 12], ['Q8', 9]],
      origs: ['混淆平方根与算术平方根', '漏写负平方根', '误添±号', '忽略算术平方根非负'] },
    { id: 't09', cat: '概念理解', name: '最简二次根式判断错', repeat: 0, earlier: [],
      qs: [['Q12(P1)', 6]],
      origs: ['误把含分母的根式当最简'] },
    { id: 't10', cat: '概念理解', name: '比较方向弄反', repeat: 0,
      earlier: [{ exam: '第二周测验（合成）', qid: 'Q11', n: 2, extra: 1 }],
      qs: [['Q8', 8]],
      origs: ['比较方向弄反', '不等号方向弄反'] },
    { id: 't11', cat: '概念理解', name: '有理数无理数判断错', repeat: 0, earlier: [],
      qs: [['Q11', 7]],
      origs: ['把分数当无理数', '把有限小数当无理数'] },
    { id: 't12', cat: '审题与条件', name: '漏看条件或只做一部分', repeat: 2,
      earlier: [{ exam: '第二周测验（合成）', qid: 'Q10', n: 3, extra: 2 }],
      qs: [['Q11', 19], ['Q10', 8]],
      origs: ['只求出b漏加k', '只写数值未给出取值范围'] },
    { id: 't13', cat: '审题与条件', name: '程序框图读错', repeat: 0, earlier: [],
      qs: [['Q6', 14]],
      origs: ['程序步骤顺序看错', '把中间结果当作输出', '只执行一步就输出'] },
    { id: 't14', cat: '过程与依据', name: '只写结果缺过程', repeat: 7,
      earlier: [{ exam: '第三周测验（合成）', qid: 'Q15', n: 3, extra: 2 }],
      qs: [['Q12(P1)', 9], ['Q12(P2)', 8], ['Q12(P4)', 7], ['Q12(P3)', 6], ['Q14(P3)', 5], ['Q14(P5)', 4], ['Q14(P7)', 3]],
      origs: ['只写正确结果无变形过程', '只写结果无有效过程', '只写错误结果无有效过程'] },
    { id: 't15', cat: '过程与依据', name: '停在中间步骤', repeat: 4, earlier: [],
      qs: [['Q12(P2)', 6], ['Q14(P8)', 6], ['Q12(P1)', 4], ['Q12(P4)', 3], ['Q17', 2]],
      origs: ['未完成求解', '停在中间结果未完成化简', '停在中间式未有理化完'] },
    { id: 't16', cat: '方法与思路', name: '有理化方法用错', repeat: 2, earlier: [],
      qs: [['Q12(P1)', 5], ['Q12(P3)', 4]],
      origs: ['同乘的因式不是共轭根式或未同乘', '误拆分为两项倒数之差'] },
  ]

  // 生成：每主题一个固定学生排列；repeatIds 放进人数最多的两题（本场反复只需 ≥2 题）；
  // 其余名额从排列尾部顺延填充；earlierIds 单独取一段，表示也在此前考试出现。
  const ids = Array.from({ length: 88 }, (_, i) => i + 1)
  const themes = themeDefs.map((def) => {
    const perm = shuffled(ids)
    const sizes = def.qs.map(q => q[1]).sort((a, b) => b - a)
    const repCap = sizes.length >= 2 ? Math.min(sizes[0], sizes[1]) : 0
    const repeatIds = perm.slice(0, Math.min(def.repeat || 0, repCap))
    const repQs = new Set(
      def.qs.map((q, j) => [q[1], j]).sort((a, b) => b[0] - a[0]).slice(0, 2).map(x => x[1]))
    let cursor = repeatIds.length
    const qs = def.qs.map(([qid, n], j) => {
      const members = new Set(repQs.has(j) ? repeatIds.slice(0, n) : [])
      while (members.size < n) {
        if (cursor >= perm.length) cursor = repeatIds.length // 回绕补数
        members.add(perm[cursor++])
      }
      return { qid, n, members: [...members] }
    })
    // 以前考试：sids 大部分取自本场成员（相邻考试起点错开 1 位，保证有人两场都错），
    // 另有少数“以前错、本场没再错”的人。
    const union = new Set(qs.flatMap(q => q.members))
    const overlapPool = shuffled([...union])
    const nonMembers = perm.filter(id => !union.has(id))
    const earlier = (def.earlier || []).map((e, ei) => ({
      exam: e.exam,
      qid: e.qid,
      sids: [...overlapPool.slice(ei, ei + Math.min(e.n, overlapPool.length)),
             ...nonMembers.slice(0, e.extra || 0)],
    }))
    // 具体表现：把每题归到一条原始错法名（轮转），人数取该题人数的一部分。
    const origins = def.origs.map((name, i) => {
      const parts = qs
        .map((q, j) => ({ q, j }))
        .filter(({ j }) => j % def.origs.length === i)
        .map(({ q }) => ({ qid: q.qid, n: Math.max(1, Math.ceil(q.n * (0.45 + rand() * 0.35))) }))
      return { name, parts }
    }).filter(o => o.parts.length)
    return {
      id: def.id, name: def.name, cat: def.cat,
      questions: qs, origins, repeatIds, earlier,
    }
  })

  return {
    exam: '第四周学情反馈（合成）',
    classNames: [CLASS_A, CLASS_B],
    earlierExams: EARLIER_EXAMS,
    questions,
    students,
    themes,
    categories: ['概念理解', '计算与化简', '审题与条件', '方法与思路', '过程与依据'],
    kinds: '数学与单位错误、过程与表达缺项',
  }
})()
