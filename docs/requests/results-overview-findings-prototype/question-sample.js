// 同一套模拟成绩供班级总览、讲评摘要和逐题表使用。
const demoQuestions = [
  '集合运算','区间表示','充分条件','命题判断','指数运算','函数定义域','绝对值','数轴与区间','函数值','幂的运算',
  '不等式','根式化简','集合关系','单调性','一次函数','分段函数代入','分段函数边界','指数比较','数形结合','函数图像','代数推理','代数式变形',
].map((topic, i) => {
  const num = i < 16 ? i + 1 : i;
  const key = i === 15 ? '16a' : i === 16 ? '16b' : String(num);
  return { key, topic, label:'第 '+num+' 题'+(i===15?'（1）':i===16?'（2）':''),
    index:i, max:i<10?4:i<15?5:i===15?2:i===16?3:6 };
});
const surnames = [...'白汪陈庄彭周韩李纪邵吴丁费夏魏方'];
const given = [...'景轩乔语暖璇牧遥桐知阑筝卓弦沐川'];
const examStudents = classRows.flatMap(({name:cls,count}, group) => {
  const names = [...new Set([...rootEntries.filter(p=>p.cls===cls).map(p=>p.name),
    ...branchGroups[group], ...(group===0?[brightEntry.name]:[])])];
  for(let i=0; names.length<count; i++){
    const candidate=surnames[(i+group*3)%16]+given[(i*3+group+Math.floor(i/16))%16];
    if(!names.includes(candidate))names.push(candidate);
  }
  return names.map((name,i) => {
    const rootCause = i<[9,14][group]?'combine':i<[24,21][group]?'simplify':null;
    const rootLost = i<[27,25][group];
    const branching = branchEntries.find(p=>p.cls===cls && p.name===name);
    const scores=demoQuestions.map(q=>{
      if(q.key==='12')return !rootLost?q.max:i%3===0?0:2;
      if(q.key==='16a')return branching?0:q.max;
      if(q.key==='16b')return branching?.both?0:q.max;
      if(q.key==='21'){
        const full = group===0 ? name===brightEntry.name || i<3 : i<9;
        return full?q.max:i%3===0?0:2;
      }
      const roll=(i*17 + q.index*11 + group*7 + (i%7)*q.index)%100;
      return roll<60+q.index%5*4?q.max:roll<89 && (q.index>=10)?Math.ceil(q.max/2):0;
    });
    const total=scores.reduce((sum,s)=>sum+s,0);
    const prior=Math.max(0,Math.min(100,total + ((i*13+group*7)%35)-17));
    return {name,cls,rootCause,scores,total,prior};
  });
});
function forClass(list,cls){return cls==='全部'?list:list.filter(p=>p.cls===cls);}
function rankInClass(p,field){return 1+examStudents.filter(x=>x.cls===p.cls&&x[field]>p[field]).length;}
function questionSummary(q,people){
  const scores=people.map(p=>p.scores[q.index]);
  const full=scores.filter(s=>s===q.max).length;
  const zero=scores.filter(s=>s===0).length;
  return {full,zero,partial:scores.length-full-zero,lost:scores.length-full,
    rate:scores.reduce((a,b)=>a+b,0)/(scores.length*q.max),zeroShare:zero/scores.length};
}
function questionViews(cls){
  const people=forClass(examStudents,cls);
  return demoQuestions.map(q=>{
    const perClass=classRows.map(c=>questionSummary(q,forClass(examStudents,c.name)).rate);
    return {...q,...questionSummary(q,people),perClass,gap:Math.abs(perClass[0]-perClass[1])};
  });
}
function percent(value){return (100*value).toFixed(1)+'%';}
function extraCauseEntries(cls){
  const people=forClass(examStudents,cls);
  return [
    {id:'simplify',short:'化简时漏了系数 2',detail:'先看 √12 怎样拆成 √4 × √3，再核对下一行的系数。'},
    {id:'combine',short:'合并时把被开方数相加',detail:'先核对化简，再看同类根式相加时改变的是哪个数。'},
  ].map(f=>({...f,people:people.filter(p=>p.rootCause===f.id)}));
}
function scoreStats(cls){
  const scores=forClass(examStudents,cls).map(p=>p.total).sort((a,b)=>a-b),n=scores.length;
  return {name:cls,count:n,avg:(scores.reduce((a,b)=>a+b,0)/n).toFixed(1),
    median:(scores[Math.floor((n-1)/2)]+scores[Math.floor(n/2)])/2,pass:percent(scores.filter(s=>s>=60).length/n),high:percent(scores.filter(s=>s>=85).length/n)};
}
