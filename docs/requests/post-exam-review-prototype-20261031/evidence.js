Object.assign(Review, (() => {
  const R=Review;
  function dialog(title,body,kind=''){
    const el=R.$('#detail-dialog');
    if(!el.open)R.ui.focus=document.activeElement;
    el.className=`detail-dialog ${kind}`;
    el.innerHTML=`<header class="dialog-header"><h2 id="dialog-title">${title}</h2>${R.btn(R.icon('close'),'close-dialog','icon-only',`aria-label="关闭${title}"`)}</header>${body}`;
    if(!el.open)el.showModal();
  }
  function closeDialog(){R.$('#detail-dialog').close();R.ui.dialog=null;R.ui.focus?.focus({preventScroll:true});}
  function evidenceRows(){
    const q=DEMO.questions[R.ui.evidenceQ], s=R.stats(q.id);
    if(R.ui.evidenceCause)return s.lost.filter(r=>r.cause===R.ui.evidenceCause);
    if(R.ui.selectedAnswer!==null)return s.lost.filter(r=>(r.answer||'未作答')===R.ui.selectedAnswer);
    return R.ui.distribution==='all'?s.all:R.ui.distribution==='unknown'?s.all.filter(r=>r.status==='unknown'):s.lost;
  }
  function evidence(qid,options={}){
    R.ui.dialog='evidence';R.ui.evidenceQ=qid;
    if(!options.keep){R.ui.evidenceCause=options.cause||'';R.ui.selectedAnswer=options.answer??null;R.ui.student=0;R.ui.distribution=options.all?'all':'lost';}
    const q=DEMO.questions[qid],s=R.stats(qid),rows=evidenceRows();
    R.ui.student=Math.min(Math.max(0,R.ui.student),Math.max(0,rows.length-1));
    const r=rows[R.ui.student],names={done:'达成',independent:'独立失分',dependent:'受前一步影响',blank:'未作答',unknown:'待核对'};
    const filterText=R.ui.evidenceCause?q.causes[R.ui.evidenceCause].name:R.ui.selectedAnswer!==null?`作答：${R.ui.selectedAnswer}`:R.ui.distribution==='all'?'全部作答':R.ui.distribution==='unknown'?'待核对':'失分作答';
    const body=`<div class="dialog-scope"><span>${R.classLabel()} · ${q.label}</span>${R.badge('合成学生与作答','accent')}<span class="spacer"></span><label for="evidence-filter">查看</label><select id="evidence-filter" data-evidence-filter><option value="lost" ${R.ui.distribution==='lost'?'selected':''}>失分作答</option><option value="all" ${R.ui.distribution==='all'?'selected':''}>全部作答</option><option value="unknown" ${R.ui.distribution==='unknown'?'selected':''}>待核对</option></select></div>
      <div class="evidence-context"><strong>${R.escape(filterText)}</strong><span>${rows.length} 人${R.ui.evidenceCause||R.ui.selectedAnswer!==null?` / 本题 ${s.lost.length} 名失分学生`:''}</span>${R.ui.evidenceCause||R.ui.selectedAnswer!==null?R.btn('取消当前分组','clear-evidence-filter','small subtle'):''}</div>
      <div class="student-evidence"><aside class="student-list" aria-label="合成学生名单">${rows.map((x,i)=>`<button data-action="student" data-index="${i}" class="student-button ${i===R.ui.student?'active':''}" aria-pressed="${i===R.ui.student}"><span>${x.student.name}</span><small>${x.student.className}</small></button>`).join('')||'<p class="caption">没有这类记录。</p>'}</aside><div class="student-detail">${r?`<div class="row between"><div><h3>${r.student.name}</h3><span class="caption">${r.student.className} · 合成记录 ${r.student.id}</span></div>${R.badge(r.score===null?'结果未知':`本问 ${r.score}/${q.max} 分`,r.score===null?'warning':r.status==='correct'?'success':'danger')}</div><section class="synthetic-answer"><div class="row between"><strong>学生具体作答</strong><span class="caption">合成文字 · 非扫描原图</span></div><blockquote>${R.escape(r.answer||'未作答')}</blockquote></section>${q.type==='解答'?`<div class="point-ledger"><h3>逐点结果（合成）</h3>${q.criteria.map((text,i)=>`<div class="point-row"><span>${i+1}. ${R.escape(text)}</span>${R.badge(names[r.states[i]],r.states[i]==='done'?'success':r.states[i]==='independent'?'danger':'warning')}</div>`).join('')}</div>`:''}<div class="reference"><strong>参考答案</strong><p>${R.escape(q.answer)}</p></div><div class="evidence-explanation"><h3>这份作答说明什么</h3><p>${r.cause?R.escape(q.causes[r.cause].explain):r.status==='correct'?'本作答项已达成。':r.status==='unknown'?'当前文字无法明确判断。须核对原卷，不能按零分或具体错因处理。':r.status==='blank'?'仅能确认未作答，不能据此判断具体知识错误。':'结果受前一步影响，不单列为独立错因。'}</p></div>`:'<div class="empty-state"><h3>本题没有待核对记录</h3><p>可以切换到失分作答或全部作答。</p></div>'}</div></div>
      <footer class="dialog-footer"><span class="caption">${r?`第 ${R.ui.student+1}/${rows.length} 位`:''} · 查看不改变成绩或训练证据</span><span class="spacer"></span>${R.btn('上一位','student-prev','',R.ui.student===0?'disabled':'')}${R.btn('下一位','student-next','',R.ui.student>=rows.length-1?'disabled':'')}${R.btn('带入课堂讲评','use-example','primary',r&&r.status!=='correct'&&r.status!=='unknown'?`data-q="${qid}" data-student="${r.student.id}"`:'disabled')}</footer>`;
    dialog('具体作答与错因证据',body,'evidence-dialog');
  }
  function help(){
    R.ui.dialog='help';dialog('原型说明',`<div class="help-body"><p>这是供教师评审的可点击原型。考试、48 名学生、逐题作答与练习均为人工构造的合成示例。</p><h3>可以直接试用</h3><ol><li>切换考试和班级，调整模块顺序或取消某个模块。</li><li>点击错答分组或常见错因，核对学生的具体作答。</li><li>进入课堂，按小问揭晓答案，展开匿名错答和教师讲解。</li><li>沿原题进入后续练习，预览学生范围、练习题与训练回收流程。</li></ol><h3>统计含义</h3><p>模块优先级按失分作答记录比例排序，一个学生的不同小问分别计数。失分分布中的百分比以本题失分学生为分母。未知结果不当作零分。示例中 95.8% 指第12题第2空有 23/24 名已评分学生失分，不是 AI 准确率。</p><h3>尚未接入</h3><p>原型未读取正式考试、扫描答卷或题库。未调用模型，未创建正式训练卷，未发布训练证据。报告版留待后续讨论。</p><p>模块归属、两空拆项与练习关联是原型的人工预设。正式接入须使用已有稳定标识与冻结快照；缺少逐空记录时不能拆猜答案。</p><h3>本机保存</h3><p>编排、讲解和练习安排保存在此预览地址的浏览器存储中。刷新可以继续。左下角“重置演示”只清除本原型保存的合成安排。</p></div><footer class="dialog-footer">${R.btn('开始评审','close-dialog','primary')}</footer>`,'help-dialog');
  }
  return {dialog,closeDialog,evidence,evidenceRows,help};
})());
