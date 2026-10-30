export const labels = {criteria:'判定点已退回',source:'资料待核对',no_link:'AI 找不到合适关联',pool:'新题型储备'};
export const steps = {analysis:{title:'补基础分析',text:'补齐缺失的解题证据、判定点或基础标签与难度。',keep:'保留已有合格分析'},types:{title:'确认题型',text:'从已有候选中确认主题型；全初中仍无合适项时转入新题型储备。',keep:'不改判定点与知识点'},knowledge:{title:'补知识点关联',text:'为作答结果或判定点补齐知识点关联。',keep:'不改判定点正文'},skills:{title:'补关键步骤关联',text:'为使用关键步骤的册补齐判定点与关键步骤之间的关联。',keep:'仅补关联，找不到时保留原因'}};
const papers=['示例 · 八上第一章单元练习','示例 · 八上期中综合练习','示例 · 八上几何专题练习'];
const templates=[
  {no:'18',type:'解答题',kind:'criteria',paper:papers[1],reason:'判定点把两个独立结论合在一起，需要核对。',stem:'在 △ABC 中，AB＝AC，D 为 BC 的中点。连接 AD。',ask:'求证：AD ⊥ BC，并说明 AD 平分 ∠BAC 的理由。',answer:'由 AB＝AC、BD＝CD、AD＝AD，可得 △ABD ≌ △ACD（SSS）。因此 ∠BAD＝∠CAD，∠ADB＝∠ADC。两角互补，所以均为 90°。',typeLabel:'利用三角形全等证明线段或角关系',knowledge:'全等三角形的判定与性质',points:['由三组对应边相等，判定 △ABD ≌ △ACD。','由全等得到 ∠BAD＝∠CAD。','由全等及邻补角关系得到 AD ⊥ BC。'],note:'退回理由：原判定点将“角平分”与“垂直”合在一项中。请分别核对两项结论。'},
  {no:'12',type:'填空题',kind:'source',paper:papers[0],reason:'原题中的指数显示不完整，需要核对题面。',stem:'若 a＝2，b＝−1，求代数式 (a＋b)²−(a−b)² 的值。',ask:'请核对原卷中的指数是否均为 2。',answer:'(a＋b)²−(a−b)²＝4ab＝−8。',typeLabel:'利用完全平方公式求值',knowledge:'完全平方公式',points:['正确展开或变形两个完全平方。','代入 a、b 后得到 −8。'],note:'资料待核对：题面与导入识别文字中的指数存在差异。'},
  {no:'21',type:'解答题',kind:'no_link',paper:papers[2],reason:'当前标准中没有可关联的关键步骤，AI 已保存无匹配理由。',stem:'点 P 在等边三角形 ABC 的边 BC 上，分别作 PE ⊥ AB、PF ⊥ AC。',ask:'说明 PE＋PF 与点 P 的位置是否有关。',answer:'把三角形的面积拆成两部分，得到 PE＋PF 等于从 A 到 BC 的高，与 P 的位置无关。',typeLabel:'通过面积关系证明线段关系',knowledge:'三角形面积',points:['连接 AP，把原三角形分成两个三角形。','分别以 AB、AC 为底表示面积。','利用 AB＝AC 得到 PE＋PF 为定值。'],note:'AI 找不到合适关联：当前关键步骤候选未涵盖“利用两部分面积和建立线段关系”。可核对判定点，或到辅助维护整理候选。'}
];
export function createData(scenario='mixed') {
  const manual=scenario==='mixed'?Array.from({length:6},(_,i)=>({...structuredClone(templates[i%3]),id:100+i,no:String(i<3?[18,12,21][i]:[19,13,22][i-3])})):[];
  const ai=['mixed','ai'].includes(scenario)?Array.from({length:12},(_,i)=>({id:200+i,no:String(i+1),paper:papers[i%3],missing:[i<3?'analysis':i<7?'types':'knowledge',...(i<3?['skills']:[])]})):[];
  const pool=['mixed','pool'].includes(scenario)?Array.from({length:8},(_,i)=>({...structuredClone(templates[2]),id:300+i,no:String(23+i),paper:papers[i%3],kind:'pool',eligible:i<6,reason:i<6?'AI 已核对全初中候选，仍没有合适题型。':'所在章尚无候选题型，按章整理时处理。',typeLabel:'尚未归类'})):[];
  return {manual,ai,pool};
}
export const icon=(name,cls='')=>'<svg class="icon '+cls+'" aria-hidden="true"><use href="icons.svg#'+name+'"></use></svg>';
export const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
