(() => {
  const R=Review;
  function shell(){
    const ready=R.state.exam==='midterm',page=R.state.page;
    return `<div class="shell"><aside class="sidebar"><div class="brand">${R.icon('book')}<span>AI 阅卷</span></div><div><p class="side-caption">考后教学</p><nav class="side-nav" aria-label="考后讲评导航">${[['prepare','list','讲评编排'],['lesson','play','课堂课件'],['practice','pen','后续练习']].map(([id,icon,text])=>R.btn(R.icon(icon)+text,'nav',page===id?'active':'',`data-page="${id}" ${!ready&&id!=='prepare'?'disabled':''}`)).join('')}</nav></div><div class="side-bottom"><p>教师评审用<br>学生与作答均为合成</p>${R.btn(R.icon('reset')+'重置演示','reset','subtle small')}${R.btn(R.icon('info')+'原型说明','help','subtle small')}</div></aside><div class="main-shell"><header class="page-heading"><div><h1>考后讲评</h1><p class="subtitle">从这次考试出发，把错因讲清楚，把练习接下去。</p></div><span class="spacer"></span>${R.badge('合成数据原型','accent')}</header><div class="scope-bar"><div class="field"><label for="exam">考试</label><select class="exam-select" id="exam" data-scope="exam">${DEMO.exams.map(x=>`<option value="${x.id}" ${R.state.exam===x.id?'selected':''}>${x.title}</option>`).join('')}</select></div><div class="field"><label for="class">班级</label><select class="class-select" id="class" data-scope="classId"><option value="a" ${R.state.classId==='a'?'selected':''}>八（1）班 · 24 人</option><option value="b" ${R.state.classId==='b'?'selected':''}>八（2）班 · 24 人</option><option value="all" ${R.state.classId==='all'?'selected':''}>两个班合并 · 48 人</option></select></div><span class="scope-meta">${ready?'6 道原题 · 8 个作答项':'尚无逐项作答记录'}<br>全部为合成示例</span></div><nav class="flow-nav" aria-label="讲评流程">${[['prepare','编排讲评'],['lesson','课堂讲评'],['practice','后续练习']].map(([id,text],i)=>`<button data-action="nav" data-page="${id}" ${page===id?'aria-current="step"':''} ${!ready&&id!=='prepare'?'disabled':''}><span class="step-num">${i+1}</span>${text}</button>`).join('')}</nav><main class="content" id="main">${!ready?pending():page==='practice'?R.practice():R.prepare()}</main><footer class="footer-bar">${!ready?`<div class="summary">资料不全，尚不能编排讲评<small>没有具体作答时不生成错答分布，也不推断学生错因</small></div><span class="spacer"></span>${R.btn('切回完整示例','ready-exam','primary')}`:page==='practice'?R.practiceFooter():R.prepareFooter()}</footer></div></div>`;
  }
  function pending(){return `<section class="empty-state" data-screen-label="资料不全"><span>${R.icon('file')}</span><h2>这场考试还缺逐项作答资料</h2><p>目前只有考试条目，没有可用的作答分布、逐点结果和错因证据。先在现有考试流程中完成导入或核对，再编排讲评。</p>${R.badge('原型空状态示例','warning')}<p class="caption">本页不会补造学生作答或自动调用模型。</p></section>`;}
  function render(){
    R.$('#app').innerHTML=R.state.page==='lesson'&&R.state.exam==='midterm'?R.lesson():shell();
    if(R.state.page==='lesson')R.scaleLesson();
  }
  R.render=render;
  function setPage(page){if(page==='lesson'){R.startLesson();return;}if(page==='practice'){R.toPractice();return;}R.state.page='prepare';R.persist();render();}
  function evidenceRefresh(){R.evidence(R.ui.evidenceQ,{keep:true});}
  document.addEventListener('click',async event=>{
    const b=event.target.closest('[data-action]');if(!b||b.disabled)return;
    const a=b.dataset.action,id=b.dataset.id,qid=b.dataset.q;
    if(a==='nav'){setPage(b.dataset.page);return;}
    if(a==='module'){R.state.module=id;R.state.qid=DEMO.modules.find(m=>m.id===id).ids[0];R.persist();render();}
    else if(a==='question'){R.state.qid=qid;R.persist();render();}
    else if(a==='up'||a==='down'){const order=R.plan().order,i=order.indexOf(id),j=i+(a==='up'?-1:1);if(j>=0&&j<order.length){[order[i],order[j]]=[order[j],order[i]];R.plan().sort='manual';R.persist();render();R.$(`[data-action="${a}"][data-id="${id}"]`)?.focus();}}
    else if(a==='restore-note'){delete R.state.notes[qid];R.persist();render();R.toast('已还原这道题的合成示例讲解。');}
    else if(a==='evidence'){R.evidence(qid);}
    else if(a==='answer-group'){R.evidence(qid,{answer:R.groups(qid)[Number(b.dataset.index)].answer});}
    else if(a==='cause'){R.evidence(qid,{cause:b.dataset.cause});}
    else if(a==='walkthrough'){R.evidence(R.items()[0].id);}
    else if(a==='student'){R.ui.student=Number(b.dataset.index);evidenceRefresh();}
    else if(a==='student-prev'||a==='student-next'){R.ui.student+=a==='student-prev'?-1:1;evidenceRefresh();}
    else if(a==='clear-evidence-filter'){R.ui.evidenceCause='';R.ui.selectedAnswer=null;R.ui.student=0;evidenceRefresh();}
    else if(a==='close-dialog'){R.closeDialog();}
    else if(a==='use-example'){
      R.closeDialog();const module=DEMO.questions[qid].module;
      R.plan().excluded=R.plan().excluded.filter(id=>id!==module);
      R.ui.exampleStudent=b.dataset.student;R.ui.exampleQ=qid;R.startLesson(qid);R.ui.showWrong=true;render();
    }
    else if(a==='help'){R.help();}
    else if(a==='start-lesson'){R.startLesson();}
    else if(a==='back-prepare'){R.state.page='prepare';R.persist();render();}
    else if(a==='slide-next'||a==='slide-prev'){R.moveSlide(a==='slide-next'?1:-1);}
    else if(a==='jump-question'){const i=R.deck().findIndex(s=>s.q?.id===qid);if(i>=0){R.ui.slide=i;R.ui.showWrong=false;R.ui.showNotes=false;render();}}
    else if(a==='reveal'){const q=R.deck()[R.ui.slide].q;if(q){R.ui.revealed[q.id]=!R.ui.revealed[q.id];render();}}
    else if(a==='toggle-wrong'){R.ui.showWrong=!R.ui.showWrong;render();}
    else if(a==='toggle-notes'){R.ui.showNotes=!R.ui.showNotes;render();}
    else if(a==='lesson-directory'){R.directory();}
    else if(a==='slide-jump'){R.ui.slide=Number(b.dataset.index);R.ui.showWrong=false;R.ui.showNotes=false;R.closeDialog();render();}
    else if(a==='fullscreen'){try{if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen();}catch(_){R.toast('当前预览窗口不支持浏览器全屏；课件仍可直接操作。');}}
    else if(a==='to-practice'){R.toPractice(qid||R.deck()[R.ui.slide]?.q?.id);}
    else if(a==='practice-source'){R.evidence(qid,{all:true});}
    else if(a==='exercise-detail'){R.exerciseDetail(qid);}
    else if(a==='add-target-exercise'){R.state.practice=[...new Set([...R.state.practice,R.exercises[qid].id])];R.persist();render();R.toast('已加入对应目标的合成练习。');}
    else if(a==='practice-preview'){R.practicePreview();}
    else if(a==='recovery-flow'){R.recoveryFlow();}
    else if(a==='save-practice'){if(R.persist()){R.closeDialog();R.toast('这份合成练习安排已保存在本机原型。');}}
    else if(a==='ready-exam'){R.state.exam='midterm';R.state.page='prepare';R.persist();render();}
    else if(a==='reset'){R.ui.dialog='reset';R.dialog('重置本原型演示',`<div class="help-body"><p>清除本预览地址保存的合成编排、讲解和练习安排，恢复初始示例。正式考试与学生数据不受影响。</p></div><footer class="dialog-footer">${R.btn('保留安排','close-dialog')}${R.btn('重置合成演示','confirm-reset','primary')}</footer>`,'help-dialog');}
    else if(a==='confirm-reset'){localStorage.removeItem(R.storeKey);R.closeDialog();location.reload();}
  });
  document.addEventListener('change',event=>{
    const el=event.target;
    if(el.hasAttribute('data-sort')){const mode=el.value;R.plan().order=mode==='chapter'?['triangle','congruence','symmetry','algebra']:[...DEMO.modules].sort((x,y)=>{const a=R.moduleStats(x),b=R.moduleStats(y);return b.lost/b.valid-a.lost/a.valid;}).map(m=>m.id);R.plan().sort=mode;R.persist();render();}
    else if(el.dataset.scope){R.state[el.dataset.scope]=el.value;R.state.targetCause='';R.state.page='prepare';R.persist();render();}
    else if(el.dataset.include){const xs=R.plan().excluded,id=el.dataset.include;R.plan().excluded=el.checked?xs.filter(x=>x!==id):[...new Set([...xs,id])];R.persist();render();}
    else if(el.hasAttribute('data-evidence-filter')){R.ui.distribution=el.value;R.ui.evidenceCause='';R.ui.selectedAnswer=null;R.ui.student=0;evidenceRefresh();}
    else if(el.hasAttribute('data-exercise')){const id=el.dataset.exercise;R.state.practice=el.checked?[...new Set([...R.state.practice,id])]:R.state.practice.filter(x=>x!==id);R.persist();el.closest('.practice-item').classList.toggle('picked',el.checked);R.$('.footer-bar').innerHTML=R.practiceFooter();R.$('#practice-alignment').innerHTML=R.alignment(R.targetQuestion());}
    else if(el.name==='audience'){R.state.audience=el.value;R.state.targetCause='';R.persist();render();}
    else if(el.hasAttribute('data-target-q')){R.state.targetQ=el.value;R.state.targetCause='';R.persist();render();}
  });
  document.addEventListener('input',event=>{const el=event.target;if(el.dataset.note){R.state.notes[el.dataset.note]=el.value;const ok=R.persist();R.$('#note-state').textContent=ok?'已保存在本机原型':'本次修改尚未保存在浏览器中';}});
  R.$('#detail-dialog').addEventListener('cancel',()=>{R.ui.dialog=null;setTimeout(()=>R.ui.focus?.focus({preventScroll:true}),0);});
  document.addEventListener('keydown',event=>{
    if(event.altKey||event.ctrlKey||event.metaKey||event.target.closest('input,textarea,select'))return;
    if(R.$('#detail-dialog').open)return;
    if(R.state.page!=='lesson')return;
    if(event.key==='ArrowRight'){event.preventDefault();R.moveSlide(1);}
    else if(event.key==='ArrowLeft'){event.preventDefault();R.moveSlide(-1);}
    else if(event.code==='Space'&&!event.target.closest('button')){event.preventDefault();const q=R.deck()[R.ui.slide].q;if(q){R.ui.revealed[q.id]=!R.ui.revealed[q.id];render();}}
    else if(event.key==='Escape'){R.state.page='prepare';R.persist();render();}
  });
  render();
})();
