KG.chainPractice = (node,target,i,diagnostic) => {
  if(target.id==='extra')return {stem:`已知 x＋${i+4}＝${i+10}。根据等式的性质1，在两边同时减去同一个数，写出 x 的值。`,answer:'x＝6',focus:'同加同减的等式变形'};
  if(node.id==='f2')return {stem:`一次函数经过 (0,${i+1}) 和 (1,${i+3})。求解析式，并写出描点画图时采用的两个点。`,answer:`y＝2x＋${i+1}；描点 (0,${i+1})、(1,${i+3})。`,focus:'求表达式后的描点任务'};
  if(node.id==='f4')return {stem:`直线 y＝2x−${2*(i+4)} 与 x 轴相交，交点横坐标为 ${i+4}。写出交点坐标，并据此写出方程 2x−${2*(i+4)}＝0 的解。`,answer:`交点为 (${i+4},0)；方程解为 x＝${i+4}。`,focus:'轴上交点的坐标次序与方程解'};
  const task=KG.chainTask(target.id,i+8);
  return {...task,focus:diagnostic?'只核对本题最终结果这一判定点':'核对本题直接任务'};
};
KG.chainTrainingSheet = state => {
  const node=state.nodes.find(n=>n.id===state.trainNode),target=KG.targetsFor(node)[0],student=KG.students.find(s=>s.id===state.student);
  const diagnostic=['none','insufficient'].includes(node.tier),consolidate=node.tier==='stable';
  const purpose=diagnostic?'诊断性练习':consolidate?'巩固讲义':'针对练习';
  const cross=target.path[0].includes('七年级');
  const scope=target.path.slice(0,3).join(' / '),count=diagnostic?1:2;
  const reasoning=node.kind==='type'?'本次直接选择图谱中的现有题型。':'本次关注的是知识点，先核对按现有词条定义预设的对应题型；不把两个节点视为同一个掌握目标。';
  let preview='';
  if(state.candidates){
    preview=target.id==='e5'?`<h3>当前演示没有可用候选</h3><div class="chain-check">本例预设候选缺少可用判定资料，因此没有入选。目标与范围保留；不会改用仅同章的题来凑数。</div><p class="sub-note">这是候选受阻的合成示例，未查询真实题库。</p>`:`<h3>${count} 道候选示例</h3>${Array.from({length:count},(_,i)=>{
      const p=KG.chainPractice(node,target,i,diagnostic);
      return `<article class="chain-candidate"><strong>示例练习 ${i+1}</strong><small>人工预设 · ${KG.escape(p.focus)}</small><p>${KG.escape(p.stem)}</p><details><summary>查看参考结果</summary><p>${KG.escape(p.answer)}</p></details></article>`;
    }).join('')}<p class="sub-note" style="margin-top:12px">数量、题面和关联均为演示预设，未运行正式目标匹配或难度规则。没有保存草稿或训练卷。</p>`;
  }
  return KG.chainSheet('训练入口预览',`${student.name} · ${purpose} · 不创建正式训练`,`<div class="chain-training-fields"><div class="chain-field"><span>当前学生</span><div><strong>${student.name}</strong><small>${student.className} · ${student.code}</small></div></div><div class="chain-field"><span>关注节点</span><div><strong>${KG.escape(node.name)}</strong><small>${KG.tiers[node.tier].label} · 仅使用本节点的合成证据</small></div></div><div class="chain-field"><span>训练目标</span><div><strong>${KG.escape(target.name)}</strong><small>${reasoning}</small></div></div><div class="chain-field"><span>明确范围</span><div><strong>${KG.escape(scope)}</strong><small>${cross?'本次明确选择七上基础回看，未把七上目标混入八上当前章。':'本次目标位于八上一次函数范围。'}</small></div></div><div class="chain-field"><span>练习用途</span><div><strong>${purpose}</strong><small>${diagnostic?'先用一题、一个结果判定点核对这个分支；不算已有失分需要。':consolidate?'供巩固使用；讲义不回收、不发布训练证据。':'先看独立失分，再核对候选题。关系本身不产生失分需要。'}</small></div></div></div><div class="chain-check">${diagnostic?'暂无足够证据确定薄弱，入口采用诊断用途。':consolidate?'当前演示记录较稳定，入口采用巩固用途。':'当前节点有独立失分示例，入口采用针对练习用途。'}正式配题仍需核对学生水平、目标、难度、近期原题与题量。</div><button class="btn primary" data-action="candidates">${state.candidates?'收起候选示例':'核对目标并预览示例'} ${KG.icon('chevron-right',15)}</button>${preview}`);
};
