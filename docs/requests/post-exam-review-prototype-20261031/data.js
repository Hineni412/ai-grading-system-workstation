/* Entirely synthetic. No exam, student, answer or model service is read. */
window.DEMO = (() => {
  const modules = [
    { id: 'congruence', title: '全等三角形', chapter: '第十二章', description: '先找对应关系，再把判定条件写完整。', minutes: 12, ids: ['19.1', '19.2'], skill: '全等判定与性质' },
    { id: 'symmetry', title: '轴对称与坐标', chapter: '第十三章', description: '分清坐标的正负与距离的非负性。', minutes: 8, ids: ['12.1', '12.2'], skill: '轴对称坐标与距离' },
    { id: 'triangle', title: '三角形的边与角', chapter: '第十一章', description: '看清角的位置，保留取值范围的边界。', minutes: 8, ids: ['6', '15'], skill: '三角形基本性质' },
    { id: 'algebra', title: '整式的乘法', chapter: '第十四章', description: '辨认运算法则，保留公式的交叉项。', minutes: 7, ids: ['3', '10'], skill: '幂的运算与完全平方公式' },
  ];
  const questions = {
    '19.1': { id:'19.1', parent:'19', label:'第19题（1）', short:'19（1）', type:'解答', module:'congruence', skill:'用三边关系证明三角形全等', max:6,
      stem:'如图，AB = AC，D 是 BC 的中点，连接 AD。', task:'（1）求证：△ABD ≌ △ACD。', figure:'triangle', answer:'AB = AC，BD = CD，AD = AD，所以 △ABD ≌ △ACD（SSS）。',
      criteria:['由已知写出 AB = AC','由中点得 BD = CD，并写出公共边 AD = AD','正确对应，使用 SSS 判定全等'],
      notes:'先让学生指出三组对应边。追问：AD 是两个三角形共有的哪一条边？最后检查字母对应顺序。',
      prompt:'全等三角形的对应顶点，能随意调换顺序吗？', takeaway:'判断依据必须和已知条件一一对应。公共边也要写。',
      causes:{ssa:{name:'全等三角形的对应顺序写错',category:'书写与规范',explain:'已列三组对应边，但作答把 △ACD 写成了 △CAD。应按对应顶点写为 △ABD ≌ △ACD。'}, missing:{name:'证明中漏写公共边',category:'过程与依据',explain:'已有 AB = AC、BD = CD，但缺少 AD = AD，判定依据不完整。'}} },
    '19.2': { id:'19.2', parent:'19', label:'第19题（2）', short:'19（2）', type:'解答', module:'congruence', skill:'用全等性质与平角关系求角', max:4,
      stem:'沿用第19题：AB = AC，D 是 BC 的中点，连接 AD。', task:'（2）求 ∠BDA 的度数，并说明理由。', figure:'triangle', answer:'由全等得 ∠BDA = ∠CDA；两角之和为 180°，所以 ∠BDA = 90°。',
      criteria:['由全等得 ∠BDA = ∠CDA','利用平角关系，求出 ∠BDA = 90°'],
      notes:'把相等的两个角标出来，再问它们合起来是什么角。前问未完成的学生先回到三组边。', prompt:'“两个角相等”之后，还需要哪一个条件？', takeaway:'相等关系与位置关系要一起使用。',
      causes:{angle:{name:'漏用两角组成平角',category:'方法与思路',explain:'已得两角相等，但没有结合 B、D、C 共线求出角度。'}} },
    '12.1': { id:'12.1', parent:'12', label:'第12题 · 第1空', short:'12 · 空1', type:'填空', module:'symmetry', skill:'写出关于 y 轴对称的点坐标', max:2,
      stem:'在平面直角坐标系中，点 P 的坐标为（3，−2）。', task:'第1空：P 关于 y 轴对称的点 Q 的坐标是 ______。', answer:'（−3，−2）', criteria:['横坐标变号，纵坐标不变'], notes:'在坐标系里先找点，再观察左右翻折。让学生说清改变的是哪一个坐标。', prompt:'关于 y 轴对称，改变的是横坐标还是纵坐标？', takeaway:'关于 y 轴对称：横变，纵不变。',
      causes:{axis:{name:'混淆关于 x 轴与 y 轴对称',category:'概念理解',explain:'写成（3，2），改变了纵坐标，实际对应关于 x 轴的对称点。'}, both:{name:'对称时两个坐标都变号',category:'概念理解',explain:'写成（−3，2），同时改变两个坐标，实际对应关于原点的中心对称。'}} },
    '12.2': { id:'12.2', parent:'12', label:'第12题 · 第2空', short:'12 · 空2', type:'填空', module:'symmetry', skill:'用纵坐标的绝对值求到 x 轴距离', max:2,
      stem:'在平面直角坐标系中，点 P 的坐标为（3，−2）。', task:'第2空：点 P 到 x 轴的距离是 ______。', answer:'2', criteria:['到 x 轴的距离等于纵坐标的绝对值'], notes:'先问距离能不能是负数。请学生从点 P 向 x 轴作垂线，再数出两个单位长度。', prompt:'−2 是纵坐标，还是到 x 轴的距离？', takeaway:'坐标可以为负数，距离不能为负数。到 x 轴的距离为 |y|。',
      causes:{sign:{name:'把带符号的坐标直接当距离',category:'概念理解',explain:'作答为 −2，使用了纵坐标，但没有取绝对值。'}, axis:{name:'混淆到 x 轴与到 y 轴的距离',category:'审题与条件',explain:'作答为 3，使用了横坐标的绝对值，实际是到 y 轴的距离。'}} },
    '6': { id:'6', parent:'6', label:'第6题', short:'6', type:'选择', module:'triangle', skill:'由不相邻内角求三角形外角', max:3,
      stem:'在 △ABC 中，∠A = 50°，∠B = 60°。延长 BC 至 D。', task:'∠ACD 的度数是（ ）。', options:['A. 70°','B. 110°','C. 120°','D. 130°'], answer:'B · 110°', correct:'B', criteria:['外角等于与它不相邻的两个内角之和'], notes:'先在图上区分内角 ACB 与外角 ACD，再用两种方法验证 110°。', prompt:'70° 对应图中的哪一个角？', takeaway:'求角前，先看顶点和两条射线。',
      causes:{inside:{name:'把内角当成外角',category:'审题与条件',explain:'选择 A，算出了内角 ∠ACB = 70°，没有继续求外角。'}, sum:{name:'外角关系使用错误',category:'概念理解',explain:'选择 C 或 D，未使用 50° + 60° 的外角关系。'}} },
    '15': { id:'15', parent:'15', label:'第15题', short:'15', type:'填空', module:'triangle', skill:'由三边关系确定整数边长', max:3,
      stem:'三角形两边长分别为 3 和 7，第三边长 x 为整数。', task:'x 的最小值是 ______。', answer:'5', criteria:['由 4 < x < 10，取最小整数 5'], notes:'把 4 和 10 画成空心端点。追问：当 x = 4 时能围成三角形吗？', prompt:'“大于 4”包含 4 吗？', takeaway:'先写严格不等式，再取整数。',
      causes:{boundary:{name:'把取值边界当成可取值',category:'概念理解',explain:'作答为 4，没有排除三边共线的边界情况。'}} },
    '3': { id:'3', parent:'3', label:'第3题', short:'3', type:'选择', module:'algebra', skill:'同底数幂相乘', max:3,
      stem:'计算 a² · a³，结果是（ ）。', task:'选择正确结果。', options:['A. a⁶','B. a⁵','C. 2a⁵','D. a'], answer:'B · a⁵', correct:'B', criteria:['同底数幂相乘，底数不变，指数相加'], notes:'把两个幂各自展开成连乘，数一共有几个 a。再对照幂的乘方。', prompt:'指数相加和指数相乘，分别适用于什么运算？', takeaway:'先看运算结构，再选法则。',
      causes:{power:{name:'相乘时把指数相乘',category:'概念理解',explain:'选择 A，把同底数幂相乘与幂的乘方混淆。'}, coeff:{name:'额外增加系数',category:'计算与化简',explain:'选择 C，把乘法误当成同类项合并。'}} },
    '10': { id:'10', parent:'10', label:'第10题', short:'10', type:'填空', module:'algebra', skill:'展开完全平方公式', max:3,
      stem:'将（a + b）² 展开。', task:'（a + b）² = ______。', answer:'a² + 2ab + b²', criteria:['完整写出三项，交叉项为 2ab'], notes:'把平方改写成两个括号相乘，画出四次分配。用 a = b = 1 验证漏项的结果。', prompt:'两个括号相乘，会得到几个乘积？', takeaway:'完全平方三项，交叉项不能漏。',
      causes:{cross:{name:'完全平方展开漏交叉项',category:'计算与化简',explain:'作答 a² + b²，漏掉两个 ab 相加得到的 2ab。'}} },
  };
  const students = Array.from({length:48},(_,i)=>({id:`S${String(i+1).padStart(2,'0')}`, name:`样例学生${String(i+1).padStart(2,'0')}`, classId:i<24?'a':'b', className:i<24?'八（1）班':'八（2）班'}));
  function record(q,s) {
    const raw = (Number(s.id.slice(1))-1)%24;
    const i = s.classId === 'a' ? raw : (raw + 6)%29;
    let answer=q.answer, cause='', states=q.criteria.map(()=> 'done'), status='correct';
    if(q.id==='19.1') {
      if(i<8){answer='AB=AC，BD=CD，AD=AD，所以 △ABD≌△CAD（SSS）。';cause='ssa';states=['done','done','independent'];}
      else if(i<15){answer='AB=AC，BD=CD，所以 △ABD≌△ACD（SSS）。';cause='missing';states=['done','independent','dependent'];}
      else if(i<19){answer='';states=['blank','blank','blank'];}
    } else if(q.id==='19.2') {
      if(raw>=22 && s.classId==='a'){answer='∠BDA = 9?°';states=['unknown','unknown'];status='unknown';}
      else if(i<10){answer='由全等可得 ∠BDA = ∠CDA，所以两角相等。';cause='angle';states=['done','independent'];}
      else if(i<16){answer='前问没有证出全等，这一问没有继续。';states=['dependent','dependent'];}
    } else {
      const patterns = {
        '12.1':[[7,'（3，2）','axis'],[10,'（−3，2）','both'],[11,'','']],
        '12.2':[[13,'−2','sign'],[19,'3','axis'],[23,'','']],
        '6':[[9,'A','inside'],[12,'C','sum'],[14,'D','sum']],
        '15':[[7,'4','boundary'],[9,'','']],
        '3':[[5,'A','power'],[7,'C','coeff'],[8,'','']],
        '10':[[5,'a² + b²','cross'],[6,'','']],
      };
      if(q.correct) answer=q.correct;
      const group=patterns[q.id].find(p=>i<p[0]);
      if(group){answer=group[1];cause=group[2];states=[answer?'independent':'blank'];}
    }
    if(status!=='unknown' && states.some(x=>x!=='done')) status=states.every(x=>x==='blank')?'blank':'lost';
    const score=status==='unknown'?null:states.filter(x=>x==='done').length*q.max/states.length;
    return {student:s,qid:q.id,answer,cause,states,status,score};
  }
  const records=Object.fromEntries(Object.values(questions).map(q=>[q.id,students.map(s=>record(q,s))]));
  return {modules,questions,students,records,exams:[{id:'midterm',title:'八年级数学 · 期中质量检测',date:'2026-10-28',ready:true},{id:'pending',title:'八年级数学 · 单元练习（资料不全示例）',date:'2026-10-21',ready:false}]};
})();
