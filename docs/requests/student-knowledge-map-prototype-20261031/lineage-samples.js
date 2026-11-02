/* 所有题目、作答、分数与档位都是合成示例。不会读取题库题面或真实学生。 */
KG.chainTask = (id, n = 2) => {
  const tasks = {
    a1: () => ({stem:`合并同类项：(${n}x＋3)＋(${n+1}x−1)。`,answer:`${2*n+1}x＋2`,wrong:`${n*(n+1)}x＋2`,issue:'同类项相加要把系数相加，不能把系数相乘。',mode:'填空结果'}),
    a2: () => ({stem:`去括号：−${n}(x−${n+1})。`,answer:`−${n}x＋${n*(n+1)}`,wrong:`−${n}x−${n*(n+1)}`,issue:'括号前的负数要乘到每一项；负数乘负数得到正数。',mode:'填空结果'}),
    a3: () => ({stem:`计算：(${n}x＋2)−(x−3)。`,answer:`${n-1}x＋5`,wrong:`${n-1}x−1`,issue:'减去括号内的 −3 应变成加 3；本题直接检查整式加减结果。',mode:'填空结果'}),
    a4: () => ({stem:`化简：${n}x−(x−${n+1})。`,answer:`${n-1}x＋${n+1}`,wrong:`${n-1}x−${n+1}`,issue:'最终化简结果失分。本条只保存填空结果，不能单靠它区分笔误和具体操作错误。',mode:'填空结果'}),
    a5: () => ({stem:`先化简，再求值：2(x＋${n})−x，其中 x＝${n+1}。`,answer:`x＋${2*n}；值为 ${3*n+1}`,wrong:`x−${2*n}；值为 ${1-n}`,issue:'展开 2(x＋n) 时常数项应为正。该过程与最终值均已给出，能核对化简环节。',mode:'逐点结果',score:2,full:6,steps:['代入字母值：达成','展开与化简：独立失分','最终数值：受前一步影响']}),
    e1: () => ({stem:`根据等式的性质1，把 x＋${n}＝${n+5} 变形为 x＝____。`,answer:`${n+5}−${n}＝5`,wrong:`${n+5}＋${n}＝${2*n+5}`,issue:'应在等式两边同时减去同一个数，不能只把左边加数去掉并在右边继续相加。',mode:'填空结果'}),
    e2: () => ({stem:`解方程：${n+1}x＋2＝${n}x＋${n+5}。`,answer:`x＝${n+3}`,wrong:`x＝${n+5}＋2＝${n+7}`,issue:'移项时应把左边的 ＋2 改为右边的 −2。该作答明确写出了错误变形。',mode:'逐点结果',score:2,full:6,steps:['合并含 x 的项：达成','常数项移项：独立失分','方程解：受前一步影响']}),
    e3: () => ({stem:`解方程：${n}(x−1)＝${n+1}x＋2。`,answer:`x＝−${n+2}`,wrong:`${n}x＋${n}＝${n+1}x＋2；x＝${n-2}`,issue:'左边展开应为 nx−n。样例把常数项写成正数，后续求解受这一步影响。',mode:'逐点结果',score:2,full:6,steps:['去括号：独立失分','移项操作：达成','方程解：受前一步影响']}),
    e4: () => ({stem:`解方程：${n}(x−1)＝${n+1}x＋${n}。`,answer:`x＝−${2*n}`,wrong:`${n}x＋${n}＝${n+1}x＋${n}；−x＝0；x＝0`,issue:'第一步去括号把常数项符号写错；之后的移项操作本身正确，求解结果受前一步影响。本题不单独替其他节点增加失分。',mode:'逐点结果',score:2,full:6,steps:['去括号：独立失分','移项操作：达成','方程解：受前一步影响']}),
    e5: () => ({stem:`解方程：x/${n}＋1＝${n+1}。`,answer:`x＝${n*n}`,wrong:`x＋1＝${n*(n+1)}；x＝${n*(n+1)-1}`,issue:'两边乘 n 时，常数项 1 也必须乘 n。',mode:'逐点结果',score:2,full:6,steps:['含分母项去分母：达成','常数项同乘：独立失分','方程解：受前一步影响']}),
    f1: () => ({stem:`按解析式 y＝${n}x＋1，当 x＝${n} 时，y＝____。`,answer:`${n*n+1}`,wrong:`${n*(n+1)}`,issue:'应先计算 nx，再加 1。这里只检查解析式代入这一分支。',mode:'填空结果'}),
    f2: () => ({stem:`用描点法画 y＝${n}x＋1。写出横坐标为 0 和 1 的两个点。`,answer:`(0,1)、(1,${n+1})`,wrong:`(0,0)、(1,${n+1})`,issue:'第一个点的纵坐标应为 1。样例用坐标转写表示描点结果，没有真实绘图扫描件。',mode:'逐点结果',score:2,full:4,steps:['x＝0 的坐标：独立失分','x＝1 的坐标：达成']}),
    f3: () => ({stem:`已知一次函数 y＝${n}x＋b 的图象经过点 (1,${n+3})，求解析式。`,answer:`y＝${n}x＋3`,wrong:`b＝${n+3}；y＝${n}x＋${n+3}`,issue:'应先代入点的两项坐标，列 n＋3＝n＋b，再求 b。不能把纵坐标直接当作截距。这里只覆盖已知斜率的单参数分支。',mode:'逐点结果',score:2,full:6,steps:['代入点列等式：独立失分','求参数 b：受前一步影响','表达式形式：达成']}),
    f4: () => ({stem:`求直线 y＝${n}x−${n*(n+1)} 与 x 轴的交点坐标。`,answer:`(${n+1},0)`,wrong:`令 y＝0，得 x＝${n+1}；交点为 (0,${n+1})`,issue:'已正确求出横坐标，但把横、纵坐标顺序写反。不能据此认定解方程环节薄弱。',mode:'逐点结果',score:4,full:6,steps:['令 y＝0：达成','解方程：达成','写交点坐标：独立失分']}),
    f5: () => ({stem:`图象上直线 y＝${n}x−${n*(n+1)} 与 x 轴交于 (${n+1},0)。利用图象关系，求方程 ${n}x−${n*(n+1)}＝0 的解。`,answer:`x＝${n+1}`,wrong:`x＝−${n*(n+1)}`,issue:'方程解对应 x 轴交点的横坐标，不能把纵轴截距当作方程解。本条只检查方程分支。',mode:'填空结果'})
  };
  const task=tasks[id]();
  const works={
    a5:`2x＋${2*n}−x＝x＋${2*n}；x＝${n+1} 时，值为 ${3*n+1}。`,
    e2:`${n+1}x−${n}x＝${n+5}−2；x＝${n+3}。`,
    e3:`${n}x−${n}＝${n+1}x＋2；−x＝${n+2}；x＝−${n+2}。`,
    e4:`${n}x−${n}＝${n+1}x＋${n}；−x＝${2*n}；x＝−${2*n}。`,
    e5:`两边同乘 ${n}，得 x＋${n}＝${n*(n+1)}；x＝${n*n}。`,
    f2:`x＝0 时 y＝1；x＝1 时 y＝${n+1}；两个点为 (0,1)、(1,${n+1})。`,
    f3:`代入 (1,${n+3})，得 ${n+3}＝${n}＋b；b＝3；y＝${n}x＋3。`,
    f4:`令 y＝0，得 ${n}x−${n*(n+1)}＝0；x＝${n+1}；交点 (${n+1},0)。`
  };
  return {...task,correctWork:works[id]||task.answer};
};
KG.chainTierFor = (student, node) => {
  if (student === 'shen') return 'none';
  if (student === 'xu') return ['a2','e4','f3'].includes(node.id) ? 'insufficient' : 'none';
  const overrides = {
    chen:{a1:'stable',a2:'unsteady',a4:'stable',e4:'unsteady',f3:'weak'},
    zhou:{a1:'stable',a2:'stable',a4:'stable',a5:'stable',e2:'stable',e3:'stable',e4:'stable',f3:'unsteady'},
    gu:{a1:'weak',a2:'weak',a3:'insufficient',a4:'weak',a5:'weak',e1:'unsteady',e4:'weak',e5:'insufficient',f3:'weak'}
  };
  return overrides[student]?.[node.id] || node.tier;
};
KG.chainRowsFor = (student, node) => {
  const tier = KG.chainTierFor(student,node), count = tier === 'none' ? 0 : tier === 'insufficient' ? 1 : 3;
  return Array.from({length:count},(_,i) => {
    const task = KG.chainTask(node.id,i+2), correct = tier === 'stable' || (tier === 'unsteady' && i > 0);
    return {...task,id:`${student}-${node.id}-${i}`,node:node.id,index:i,accepted:true,
      exam:node.stage === 'function' ? ['八上阶段练习','八上联结练习','八上复习练习'][i] : ['七上基础回看一','七上基础回看二','七上基础回看三'][i],
      q:`示例第${i+1}题`,correct,score:correct ? (task.full || 3) : (task.score || 0),full:task.full || 3,
      work:correct ? task.correctWork : task.wrong,reason:correct ? `本条示例作答与参考结果相符，只作为“${node.name}”的独立记录。` : task.issue};
  });
};
KG.chainProfile = student => KG.chainNodes.map(n => ({...n,tier:KG.chainTierFor(student,n),rows:KG.chainRowsFor(student,n)}));
KG.pendingChainRow = student => ({...KG.chainTask('e4',5),id:`${student}-e4-pending`,node:'e4',index:99,exam:'待核对练习',q:'示例补交题',accepted:false,correct:false,score:null,full:6,work:'作答转写仍待核对',reason:'本条尚无已确认的最终结果，不按零分计入节点，也不改变本节点的观测次数。'});
