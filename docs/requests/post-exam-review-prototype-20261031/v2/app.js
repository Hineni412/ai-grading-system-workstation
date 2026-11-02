(()=>{
 const R=LiveReview,S=R.state;
 function scopes(){return `<div class="scope-bar"><div class="field"><label for="exam">考试</label><select class="exam-select" id="exam" data-exam>${S.data.exams.map(e=>`<option value="${e.id}" ${e.id===S.data.session_id?'selected':''}>${R.esc(e.title)}</option>`).join('')}</select></div><div class="field"><label for="class">班级</label><select class="class-select" id="class" data-class><option value="" ${!S.data.class_name?'selected':''}>全部班级 · ${S.data.classes.reduce((n,c)=>n+c.count,0)} 人</option>${S.data.classes.map(c=>`<option value="${R.esc(c.name)}" ${c.name===S.data.class_name?'selected':''}>${R.esc(c.name)} · ${c.count} 人</option>`).join('')}</select></div><div class="scope-meta">${S.data.students} 名有效成绩学生 · ${S.data.questions.length} 个评分项<br>读取现有结果 · 未调用 AI</div></div>`;}
 function shell(){return `<div class="shell real-shell"><aside class="sidebar"><div class="brand">${R.icon('book')}<span>AI 阅卷</span></div><div><p class="side-caption">考试阅卷</p><nav class="side-nav" aria-label="现有模块"><span class="side-static">考试与答卷</span>${R.btn(R.icon('chart')+'成绩中心','diagnosis','active')}<span class="side-static">题库与组卷</span><span class="side-static">知识训练</span></nav></div><div class="side-bottom"><p>本机真实数据<br>只读教师评审</p>${R.btn(R.icon('info')+'原型说明','help','subtle small')}</div></aside><div class="main-shell"><header class="page-heading"><div><div class="live-breadcrumb">成绩中心 / 试题诊断</div><h1>${S.page==='diagnosis'?'试题诊断':'考后讲评'}</h1></div><span class="spacer"></span>${R.badge('真实数据 · 只读原型','accent')}${S.page!=='diagnosis'?R.btn(R.icon('back')+'返回试题诊断','diagnosis','small subtle'):''}</header>${S.data?scopes():''}${S.page==='diagnosis'?'':`<nav class="flow-nav" aria-label="讲评流程">${[['prepare','按联系编排'],['lesson','课堂预览'],['practice','后续练习']].map(([id,label],i)=>`<button data-a="${id==='lesson'?'start-lesson':id}" ${S.page===id?'aria-current="step"':''} ${id==='lesson'&&!R.chosenIds().length?'disabled':''}><span class="step-num">${i+1}</span>${label}</button>`).join('')}<span class="spacer"></span><span class="flow-note">本地初稿，可由教师调整</span></nav>`}<main class="content" id="main">${S.page==='diagnosis'?R.diagnosis():S.page==='practice'?R.practice():R.prepare()}</main><footer class="footer-bar">${S.page==='diagnosis'?`<div class="summary">讲评融入现有试题诊断<small>题库提供关联，考试提供真实作答证据</small></div><span class="spacer"></span>${R.btn('编排讲评'+R.icon('next'),'prepare','primary')}`:S.page==='practice'?`<div class="summary">已勾选 <b id="candidate-count">${S.chosen.length}</b> 道题库候选<small>仅预览，不创建正式训练卷，不发布训练证据</small></div><span class="spacer"></span>${R.btn('返回编排','prepare')}${R.btn('预览练习安排','practice-plan','primary',!S.chosen.length?'disabled':'')}`:R.prepareFooter()}</footer></div></div>`;}
 function render(){
  if(S.loading||!S.data){R.$('#app').innerHTML=`<div class="empty-state main-loading"><h1>${S.error?'资料暂时无法读取':'正在读取真实考试'}</h1><p>${R.esc(S.error||'只读装配现有成绩、题库关联与作答证据。')}</p>${S.error?R.btn('重新读取','reload','primary'):''}</div>`;return;}
  R.$('#app').innerHTML=S.page==='lesson'?R.lesson():shell();R.math();if(S.page==='lesson')R.scaleClass();
  document.querySelectorAll('img').forEach(img=>img.addEventListener('error',()=>{if(img.classList.contains('failed-image'))return;img.classList.add('failed-image');const p=document.createElement('p');p.className='image-missing';p.textContent='原卷或配图暂无法读取，请换一份样本核对。';img.after(p);},{once:true}));
 }
 R.render=render;
 async function page(name){S.page=name;if(name==='practice')await R.ensurePractice(S.qid);else render();}
 async function frame(delta){if(!S.item)return;const fs=R.frames(S.item);if(delta>0&&S.frame>=fs.length-1){await R.goQuestion(S.lessonIndex+1);return;}S.frame=Math.max(0,Math.min(fs.length-1,S.frame+delta));render();}
 function moveModule(id,delta){const m=R.module(id),peers=S.data.modules.filter(x=>(x.ids.length>1&&!x.needs_review)===(m.ids.length>1&&!m.needs_review)),i=peers.indexOf(m),other=peers[i+delta];if(!other)return;const a=S.data.modules.indexOf(m),b=S.data.modules.indexOf(other);[S.data.modules[a],S.data.modules[b]]=[other,m];render();}
 document.addEventListener('click',async event=>{
  const b=event.target.closest('[data-a]');if(!b||b.disabled)return;const a=b.dataset.a;
  try{
   if(a==='prepare'||a==='diagnosis'||a==='practice'){await page(a);}
   else if(a==='module'){S.module=b.dataset.id;await R.loadItem(R.ids(R.module())[0]);}
   else if(a==='question'){await R.loadItem(b.dataset.q);}
   else if(a==='open-from-diagnosis'){S.page='prepare';S.module=S.data.modules.find(m=>m.ids.includes(b.dataset.q)).id;await R.loadItem(b.dataset.q);}
   else if(a==='module-up'||a==='module-down'){moveModule(b.dataset.id,a==='module-up'?-1:1);}
   else if(a==='question-earlier'||a==='question-later'){const m=R.module(),order=R.ids(m).slice(),i=order.indexOf(S.qid),j=i+(a==='question-earlier'?-1:1);if(j>=0&&j<order.length){[order[i],order[j]]=[order[j],order[i]];S.orders[m.id]=order;render();}}
   else if(a==='reload'){await R.$('#dialog').addEventListener('cancel',()=>{if(S.exporting)S.exportController?.abort();});
 R.load();}
   else if(a==='reload-item'){await R.loadItem(S.qid);}
   else if(a==='close-dialog'){R.close();}
   else if(a==='evidence'){R.evidence();}
   else if(a==='zoom-crop'){R.zoom();}
   else if(a==='choose-evidence'){S.samples[S.qid]=Number(b.dataset.key);R.close();render();R.toast('已将这份真实错答选入本问讲评。');}
   else if(a==='cause'){const cause=S.item.causes[Number(b.dataset.index)];const ids=[...new Set((cause.evidence||[]).flatMap(e=>e.student_ids||[]))];R.evidence(ids.length?{student_ids:ids}:null);}
   else if(a==='distribution'){R.evidence(S.item.distribution.groups[Number(b.dataset.index)]);}
   else if(a==='start-lesson'){await R.startLesson();}
   else if(a==='next-frame'){await frame(1);}
   else if(a==='previous-frame'){await frame(-1);}
   else if(a==='frame-jump'){S.frame=Number(b.dataset.index);render();}
   else if(a==='next-question'){await R.goQuestion(S.lessonIndex+1);}
   else if(a==='previous-question'){await R.goQuestion(S.lessonIndex-1);}
   else if(a==='lesson-directory'){R.lessonDirectory();}
   else if(a==='question-jump'){R.close();await R.goQuestion(Number(b.dataset.index));}
   else if(a==='export'){await R.prepareExport();}
   else if(a==='download-export'){const link=document.createElement('a');link.href=S.exportUrl;link.download=S.data.demo?'TEST-post-exam-review.html':'考后讲评课件.html';link.click();R.toast('已交给浏览器保存独立 HTML 课件。');}
   else if(a==='training-flow'){R.dialog('沿用现有训练流程',`<div class="help-body"><p>核对练习与学生范围 → 生成训练卷草稿 → 审核与打印 → 回收判定 → 教师复核 → 确认并更新掌握度。</p><p>本原型停在练习安排预览，不执行上述正式写入。讲义不回收、不发布训练证据。</p></div><footer class="dialog-footer">${R.btn('返回练习','close-dialog','primary')}</footer>`);}
   else if(a==='practice-plan'){const items=S.practiceData.items.filter(c=>S.chosen.includes(c.id));R.dialog('练习安排预览',`<div class="help-body"><p>${items.length} 道候选 · ${S.subgroup?S.item.records.filter(r=>r.lost).length:S.data.students} 名学生</p><p class="caption">学生范围：${S.subgroup?'本题未满分学生':'当前考试有效成绩学生'}。未执行学生适合难度筛选。</p>${items.map((c,i)=>`<section class="practice-plan-item"><h3>${i+1}. 题库 #${c.id}</h3><p class="math-text">${R.esc(c.text)}</p></section>`).join('')}</div><footer class="dialog-footer"><span class="caption">没有创建训练卷或训练证据</span><span class="spacer"></span>${R.btn('返回调整','close-dialog','primary')}</footer>`,'practice-preview-dialog');}
   else if(a==='help'){R.dialog('真实数据原型说明',`<div class="help-body"><p>当前页面只读现有考试、题库与原卷。默认选择已有作答文字与逐点结果较完整的考试，可切换其他场次。</p><h3>编排依据</h3><p>先按共享主题型、直接知识关联或冻结关键步骤组成模块。没有强关联的题单列。模块内的主讲、对比和难度顺序为本地规则初稿，需要教师核对。</p><h3>课堂与导出</h3><p>每问可选真实错答，并指定插在某个判定点前。系统内预览与导出使用同一套课件渲染。导出会在浏览器内存中装配所选题目和图片，只有点击下载时才保存课件。</p><h3>数据边界</h3><p>本原型不调用模型、不修改考试或题库，不把真实题面和学生原卷复制到原型目录。编辑与选择只留在本次页面内存，刷新后重新读取。</p><p>原卷样本使用编号展示。编号不是合成学生；统计和图片都来自真实记录。后续练习只展示同型候选，不冒充已经通过个性化推荐。</p></div><footer class="dialog-footer">${R.btn('开始评审','close-dialog','primary')}</footer>`);}
  }catch(e){R.toast('操作未完成：'+e.message);}
 });
 document.addEventListener('change',async event=>{const e=event.target;try{
  if(e.hasAttribute('data-exam'))await R.load(Number(e.value),'');
  else if(e.hasAttribute('data-class'))await R.load(S.data.session_id,e.value);
  else if(e.hasAttribute('data-include')){const id=e.dataset.include;e.checked?S.excluded.delete(id):S.excluded.add(id);render();}
  else if(e.hasAttribute('data-sample')){S.samples[S.qid]=Number(e.value);render();}
  else if(e.hasAttribute('data-slot')){S.slots[S.qid]=e.value;R.toast('原卷插入位置已更新。');}
  else if(e.hasAttribute('data-candidate')){const id=Number(e.dataset.candidate);S.chosen=e.checked?[...new Set([...S.chosen,id])]:S.chosen.filter(x=>x!==id);R.$('#candidate-count').textContent=S.chosen.length;R.$('[data-a="practice-plan"]').disabled=!S.chosen.length;}
  else if(e.name==='audience'){S.subgroup=e.value==='lost';render();}
 }catch(error){R.toast(error.message);}});
 document.addEventListener('input',event=>{if(event.target.hasAttribute('data-note'))S.notes[S.qid]=event.target.value;});
 document.addEventListener('keydown',async event=>{if(event.ctrlKey||event.metaKey||event.altKey||event.target.closest('input,select,textarea')||R.$('#dialog').open||S.page!=='lesson')return;if(event.key==='ArrowRight'||(event.code==='Space'&&!event.target.closest('button'))){event.preventDefault();await frame(1);}else if(event.key==='ArrowLeft'){event.preventDefault();await frame(-1);}else if(event.key==='Escape'){S.page='prepare';render();}});
 R.$('#dialog').addEventListener('cancel',()=>{if(S.exporting)S.exportController?.abort();});
 R.load();
})();
