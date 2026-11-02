Object.assign(Review, (() => {
  const R=Review;
  function deck(){return [...R.included().flatMap(m=>[{kind:'module',module:m},...m.ids.map(id=>({kind:'question',module:m,q:DEMO.questions[id]}))]),{kind:'end'}];}
  function startLesson(qid){
    if(!R.included().length){R.toast('请先安排至少一个知识模块。');return;}
    R.state.page='lesson';R.ui.revealed={};R.ui.showWrong=false;R.ui.showNotes=false;
    const slides=deck();R.ui.slide=qid?Math.max(0,slides.findIndex(s=>s.q?.id===qid)):0;
    R.persist();R.render();
  }
  function example(q){
    const requested=R.ui.exampleQ===q.id&&R.ui.exampleStudent&&R.records(q.id).find(r=>r.student.id===R.ui.exampleStudent&&r.status!=='correct'&&r.status!=='unknown');
    return requested||R.causes(q.id)[0]?.rows[0]||R.stats(q.id).lost[0];
  }
  function moduleSlide(m){const s=R.moduleStats(m);return `<div class="module-slide"><section class="module-intro"><div class="slide-module-no">模块 ${R.included().findIndex(x=>x.id===m.id)+1} / ${R.included().length}</div><h1>${m.title}</h1><p>${m.description}</p><div class="module-slide-stat"><strong class="num">${R.pct(s.lost,s.valid)}</strong><span>本模块失分作答项比例<br>${s.lost}/${s.valid} 条已评分作答记录</span></div><p class="slide-footnote">同一学生的不同作答项分别计数${s.unknown?`；另有 ${s.unknown} 条结果待核对`:''}。</p></section><section class="module-question-list"><h2>这节课，把这两处讲清楚</h2>${m.ids.map(id=>{const q=DEMO.questions[id],t=R.stats(id);return `<button data-action="jump-question" data-q="${id}" class="module-question-button"><span class="slide-q-number">${q.short}</span><span><strong>${q.skill}</strong><small>${q.type} · ${t.lost.length}/${t.valid.length} 人失分</small></span>${R.icon('chevron')}</button>`;}).join('')}<div class="lesson-route"><span>原题</span>${R.icon('arrow')}<span>典型错答</span>${R.icon('arrow')}<span>讲解</span>${R.icon('arrow')}<span>再练</span></div><p class="slide-footnote">先独立思考，再按小问揭晓。</p></section></div>`;}
  function questionSlide(slide){
    const q=slide.q,s=R.stats(q.id),revealed=R.ui.revealed[q.id],wrong=example(q);
    return `<article class="question-slide"><header class="slide-question-heading"><div class="row"><span class="slide-q-number">${q.short}</span><div><h1>${q.type==='填空'&&q.parent==='12'?'同一道题，分空讲清楚':q.skill}</h1><span>${slide.module.title} · ${q.label}</span></div></div><span class="slide-loss">${s.lost.length}/${s.valid.length} 人失分<span>${R.pct(s.lost.length,s.valid.length)}</span></span></header><div class="slide-columns"><section class="slide-original">${R.question(q)}<div class="answer-reveal ${revealed?'shown':''}">${revealed?`<strong>参考答案 · 本问已揭晓</strong><p>${R.escape(q.answer)}</p>`:`<strong>参考答案尚未揭晓</strong><p>先说思路，再看答案。</p>`}</div></section><aside class="slide-discussion">${R.ui.showWrong&&wrong?`<span class="slide-small-title">匿名典型错答 · 合成示例</span><blockquote>${R.escape(wrong.answer||'未作答')}</blockquote><p class="slide-wrong-explanation">${wrong.cause?R.escape(q.causes[wrong.cause].name):'只展示作答，不猜测未作答原因。'}</p>`:`<span class="slide-small-title">先想一想</span><h2>${q.prompt}</h2><p>说出依据，比只报答案更重要。</p>`}<div class="discussion-takeaway">${revealed?`<strong>记住这一点</strong><p>${q.takeaway}</p>`:`<p>先说出判断依据，再揭晓本问答案。</p>`}</div></aside></div></article>`;
  }
  function endSlide(){return `<div class="end-slide"><div>${R.icon('check')}<h1>讲清楚之后，再做一次</h1><p>把讲过的知识，用新的题目检查一次。</p></div><div class="end-targets">${R.included().map(m=>`<div><strong>${m.title}</strong><span>${m.ids.map(id=>DEMO.questions[id].short).join('、')} → 关联练习</span></div>`).join('')}</div>${R.btn('查看后续练习'+R.icon('arrow'),'to-practice','primary')}<p class="slide-footnote">本原型只预览练习安排，不创建正式训练卷或训练证据。</p></div>`;}
  function lesson(){
    const slides=deck();R.ui.slide=Math.min(R.ui.slide,slides.length-1);
    const slide=slides[R.ui.slide],q=slide.q;
    return `<main class="lesson-shell" id="main" data-screen-label="课堂讲评"><header class="lesson-topbar">${R.btn(R.icon('back')+'返回备课','back-prepare','subtle')}<span class="lesson-title">考后讲评 · ${R.classLabel()}</span>${R.badge('合成数据原型','accent')}<span class="spacer"></span>${R.btn(R.icon('list')+'目录','lesson-directory','small')}${R.btn(R.icon('expand')+'全屏','fullscreen','small')}</header><section class="lesson-stage" aria-label="讲评课件"><div class="slide-mount"><div class="slide-canvas" data-screen-label="${q?q.label:slide.module?.title||'后续练习'}">${slide.kind==='module'?moduleSlide(slide.module):q?questionSlide(slide):endSlide()}</div></div></section>${q&&R.ui.showNotes?`<aside class="teacher-dock"><div class="row between"><h2>教师讲解 · ${q.label}</h2>${R.btn(R.icon('close'),'toggle-notes','icon-only','aria-label="收起教师讲解"')}</div><p>${R.escape(R.note(q))}</p></aside>`:''}<footer class="lesson-controls"><div class="row">${R.btn(R.icon('back'),'slide-prev','icon-only',`aria-label="上一页" ${R.ui.slide===0?'disabled':''}`)}<span class="slide-counter num">${R.ui.slide+1} / ${slides.length}</span>${R.btn(R.icon('chevron'),'slide-next','icon-only',`aria-label="下一页" ${R.ui.slide===slides.length-1?'disabled':''}`)}</div><span class="keyboard-hint">← → 翻页${q?' · 空格揭晓':''}</span><span class="spacer"></span>${q?`${R.btn(R.ui.showWrong?'收起典型错答':'典型错答','toggle-wrong',R.ui.showWrong?'selected':'',`aria-pressed="${R.ui.showWrong}"`)}${R.btn(R.icon('pen')+'教师讲解','toggle-notes',R.ui.showNotes?'selected':'',`aria-pressed="${R.ui.showNotes}"`)}${R.btn(R.ui.revealed[q.id]?'隐藏本问答案':'揭晓本问答案','reveal','primary')}${R.btn('去练同类题'+R.icon('arrow'),'to-practice','subtle',`data-q="${q.id}"`)}`:R.btn(slide.kind==='end'?'进入后续练习'+R.icon('arrow'):'开始本模块'+R.icon('arrow'),slide.kind==='end'?'to-practice':'slide-next','primary')}</footer></main>`;
  }
  let observer;
  function scaleLesson(){
    observer?.disconnect();
    const mount=R.$('.slide-mount'),canvas=R.$('.slide-canvas');if(!mount||!canvas)return;
    const resize=()=>{const scale=Math.min(mount.clientWidth/1280,mount.clientHeight/720);canvas.style.transform=`translate(-50%,-50%) scale(${scale})`;};
    observer=new ResizeObserver(resize);observer.observe(mount);resize();
  }
  function directory(){R.ui.dialog='directory';const slides=deck();R.dialog('讲评目录',`<div class="directory-list">${slides.map((s,i)=>`<button data-action="slide-jump" data-index="${i}" class="${i===R.ui.slide?'active':''}"><span class="num">${i+1}</span><span>${s.kind==='module'?`${s.module.title} · 模块导入`:s.q?`${s.q.label} · ${s.q.skill}`:'讲评结束 · 后续练习'}</span>${i===R.ui.slide?R.badge('当前页','accent'):R.icon('chevron')}</button>`).join('')}</div>`,'directory-dialog');}
  function moveSlide(delta){const slides=deck();R.ui.slide=Math.max(0,Math.min(slides.length-1,R.ui.slide+delta));R.ui.showWrong=false;R.ui.showNotes=false;R.render();}
  return {deck,startLesson,lesson,scaleLesson,directory,moveSlide};
})());
