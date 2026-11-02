Object.assign(Review, (() => {
  const R=Review;
  const exercises={
    '19.1':{id:'P-C1',stem:'已知 AB = CD，AC = BD，连接 AD。写出证明 △ABD ≌ △DCA 所需的三组边关系，并说明判定方法。',answer:'AB = DC，BD = CA，AD = DA；SSS。',point:'三组对应边完整，SSS 及字母顺序正确',level:'基础'},
    '19.2':{id:'P-C2',stem:'AB = AC，D 在 BC 上，且 AD 平分 ∠BAC。证明 AD ⊥ BC。',answer:'由 SAS 得 △ABD ≌ △ACD，得到两个相等的邻补角，各为 90°。',point:'把全等得到的角相等与平角关系结合',level:'进阶'},
    '12.1':{id:'P-S1',stem:'点 A（−4，1）关于 y 轴对称的点为 B。写出 B 的坐标，并说明哪个坐标改变。',answer:'B（4，1）。横坐标变号，纵坐标不变。',point:'关于 y 轴对称的坐标变化正确',level:'基础'},
    '12.2':{id:'P-S2',stem:'点 M（−4，−3）到 x 轴、y 轴的距离分别是多少？',answer:'分别是 3、4。',point:'区分两条坐标轴，并使用坐标的绝对值',level:'基础'},
    '6':{id:'P-T1',stem:'△ABC 的两个内角分别为 45°、65°。求第三个顶点处的外角。',answer:'110°。',point:'正确使用外角与不相邻内角的关系',level:'基础'},
    '15':{id:'P-T2',stem:'三角形两边长为 4 和 9，第三边长为整数。第三边最小是多少？',answer:'6。因为 5 < x < 13。',point:'排除边界值后正确取最小整数',level:'基础'},
    '3':{id:'P-A1',stem:'计算 b³ · b⁴，并说明指数如何变化。',answer:'b⁷；指数相加。',point:'使用同底数幂相乘法则',level:'基础'},
    '10':{id:'P-A2',stem:'展开（m + 2n）²。',answer:'m² + 4mn + 4n²。',point:'交叉项与平方项均正确',level:'基础'},
  };
  function targetQuestion(){const qs=R.items();return DEMO.questions[R.state.targetQ]&&qs.some(q=>q.id===R.state.targetQ)?DEMO.questions[R.state.targetQ]:qs[0];}
  function audience(){
    if(R.state.audience==='class')return DEMO.students.filter(s=>R.state.classId==='all'||s.classId===R.state.classId);
    const q=targetQuestion();if(!q)return [];
    return R.stats(q.id).lost.filter(r=>!R.state.targetCause||r.cause===R.state.targetCause).map(r=>r.student);
  }
  function selectedExercises(){return R.items().filter(q=>R.state.practice.includes(exercises[q.id].id)).map(q=>({q,...exercises[q.id]}));}
  function toPractice(qid){
    const q=DEMO.questions[qid]||targetQuestion();
    R.state.page='practice';
    if(q){R.state.targetQ=q.id;const m=DEMO.modules.find(m=>m.id===q.module);if(!R.state.practice.length)R.state.practice=m.ids.map(id=>exercises[id].id);}
    R.persist();R.render();
  }
  function alignment(q){
    if(R.state.audience!=='focus')return '';
    const ex=exercises[q.id];
    if(R.state.practice.includes(ex.id))return `<p class="caption">已选 ${ex.id}，覆盖当前原题的练习目标（人工预设）。</p>`;
    return `<div class="unavailable">已选练习尚未覆盖${q.label}的目标。${R.btn('加入该目标的练习','add-target-exercise','small',`data-q="${q.id}"`)}</div>`;
  }
  function practice(){const q=targetQuestion(),people=audience();if(!q)return `<div class="empty-state"><h2>请先安排讲评内容</h2>${R.btn('返回讲评编排','back-prepare','primary')}</div>`;
    return `<div class="practice-layout" data-screen-label="后续练习"><section class="practice-main"><header><h2>从讲过的原题，接到新练习</h2><p class="muted">题目关联与难度均为人工预设的合成示例，尚未经过正式推荐器筛选。</p></header><div class="practice-table-heading"><span>原题与练习目标</span><span>新练习（合成）</span><span>安排</span></div><div class="practice-list">${[...R.items()].sort((a,b)=>Number(b.id===q.id)-Number(a.id===q.id)).map(x=>{const ex=exercises[x.id],checked=R.state.practice.includes(ex.id);return `<article class="practice-item ${checked?'picked':''}"><div>${x.id===q.id?R.badge('当前讲评目标','accent'):''}<button class="text-link" data-action="practice-source" data-q="${x.id}">${x.label}${R.icon('chevron')}</button><p>${x.skill}</p><span class="caption">原题失分 ${R.stats(x.id).lost.length}/${R.stats(x.id).valid.length} 人</span></div><div><div class="row"><strong>${ex.id}</strong>${R.badge(ex.level)}<span class="caption">教师预设</span></div><p class="question-document">${ex.stem}</p>${R.btn('看答案与判定点','exercise-detail','small subtle',`data-q="${x.id}"`)}</div><label class="practice-picker"><input class="practice-check" type="checkbox" data-exercise="${ex.id}" ${checked?'checked':''}><span class="sr-only">安排${ex.id}</span></label></article>`;}).join('')}</div></section><aside class="practice-aside"><h2>练给谁</h2><div class="audience-options"><label><input type="radio" name="audience" value="class" ${R.state.audience==='class'?'checked':''}><span><strong>全班巩固</strong><small>所选班级同题同序</small></span></label><label><input type="radio" name="audience" value="focus" ${R.state.audience==='focus'?'checked':''}><span><strong>按原题失分范围补练</strong><small>人工选定一组学生</small></span></label></div>${R.state.audience==='focus'?`<div class="field"><label for="practice-target">学生范围依据</label><select id="practice-target" data-target-q>${R.items().map(x=>`<option value="${x.id}" ${q.id===x.id?'selected':''}>${x.label} · 失分学生</option>`).join('')}</select></div>${R.state.targetCause?`<p class="caption">限定错因：${R.escape(q.causes[R.state.targetCause]?.name||'')}</p>`:''}`:''}<div class="audience-summary"><strong class="num">${people.length}</strong><span>名合成学生</span><p>${R.state.audience==='class'?R.classLabel():`${q.label}中${R.state.targetCause?'有此错因的':'未拿满分的'}学生`}</p></div><div id="practice-alignment">${alignment(q)}</div><div class="audience-students">${people.map(s=>`<span>${s.name}</span>`).join('')||'<p class="caption">当前范围没有学生。</p>'}</div><p class="caption">这是一份范围预览。未核算每名学生的适合难度，也未运行个人或小组选题规则。</p><div class="practice-followup"><h3>需要回收结果时</h3><p>沿用现有训练卷流程：审核题目 → 打印 → 回收判定 → 教师复核 → 确认并更新掌握度。</p>${R.btn('查看回收流程','recovery-flow','small')}</div></aside></div>`;
  }
  function practiceFooter(){const selected=selectedExercises(),people=audience();return `<div class="summary">已选 <b>${selected.length}</b> 道练习 · <b>${people.length}</b> 名合成学生<small>本次只预览安排；讲义不回收、不更新掌握度</small></div><span class="spacer"></span>${R.btn('返回讲评编排','back-prepare')}${R.btn('预览练习安排','practice-preview','primary',!selected.length||!people.length?'disabled':'')}`;}
  function exerciseDetail(qid){const q=DEMO.questions[qid],ex=exercises[qid];R.ui.dialog='exercise';R.dialog('练习答案与判定点',`<div class="help-body"><div class="row"><h3>${ex.id}</h3>${R.badge('合成练习','accent')}${R.badge(ex.level)}</div><p class="question-document">${ex.stem}</p><div class="reference"><strong>参考答案</strong><p>${ex.answer}</p></div><h3>无分判定点</h3><p>${ex.point}</p><h3>与原题的联系</h3><p>${q.label} → ${q.skill} → ${ex.id}。本次由教师预设此关联，未使用真实题库标识或冻结快照。</p><p class="caption">基础与进阶是原型预设标签。不能据此断言已适合当前学生。</p></div><footer class="dialog-footer">${R.btn('返回练习安排','close-dialog','primary')}</footer>`,'help-dialog');}
  function practicePreview(){const es=selectedExercises(),people=audience();if(!es.length||!people.length)return;R.ui.dialog='practice';R.dialog('练习安排预览',`<div class="practice-preview"><div class="row between"><div><h3>${R.classLabel()} · 讲后练习</h3><p class="caption">${es.length} 道题 · ${people.length} 名合成学生 · 同题同序预览<br>学生范围：${R.state.audience==='class'?R.classLabel():targetQuestion().label+'的失分学生'}</p></div>${R.badge('未生成正式训练卷','warning')}</div>${es.map((e,i)=>`<section><h3>${i+1}. ${e.id} <span class="caption">来自${e.q.label}</span></h3><p class="question-document">${e.stem}</p><p class="caption">练习目标：${e.q.skill}</p></section>`).join('')}<div class="unavailable">预览不打印、不调用模型、不生成训练证据。后续若只导出讲义，讲义不回收；若要回收并更新掌握度，须进入正式训练卷流程。</div></div><footer class="dialog-footer"><span class="caption">保存后刷新，可继续查看本机合成安排</span><span class="spacer"></span>${R.btn('返回调整','close-dialog')}${R.btn('保留这份练习安排','save-practice','primary')}</footer>`,'practice-preview-dialog');}
  function recoveryFlow(){R.ui.dialog='flow';R.dialog('沿用现有训练回收流程',`<div class="help-body"><p>下面说明正式系统已有的流程。本原型不会执行这些操作。</p><ol class="flow-explanation"><li><strong>审核题目</strong><p>核对题面、答案与无分判定点，确认训练目标与学生范围。</p></li><li><strong>打印训练卷</strong><p>冻结每名学生的题目、答案、判定点与来源快照。讲义不走此流程。</p></li><li><strong>回收并判定</strong><p>按达成点数与总判定点数表达。未知或未完成不补零。</p></li><li><strong>教师复核</strong><p>核对每个判定点。教师锁定结果优先于模型候选。</p></li><li><strong>确认并更新掌握度</strong><p>只有教师确认后才发布已完成题目的有效证据。考试成绩与排名不变。</p></li></ol></div><footer class="dialog-footer">${R.btn('返回后续练习','close-dialog','primary')}</footer>`,'help-dialog');}
  return {exercises,alignment,targetQuestion,audience,selectedExercises,toPractice,practice,practiceFooter,exerciseDetail,practicePreview,recoveryFlow};
})());
