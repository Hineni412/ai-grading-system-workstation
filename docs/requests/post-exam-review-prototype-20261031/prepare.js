Object.assign(Review, (() => {
  const R=Review;
  function moduleRow(m,i){
    const s=R.moduleStats(m), excluded=R.plan().excluded.includes(m.id);
    return `<article class="module-row ${R.state.module===m.id?'selected':''} ${excluded?'excluded':''}" data-module="${m.id}">
      <button class="module-main" data-action="module" data-id="${m.id}" aria-pressed="${R.state.module===m.id}"><span class="module-number">${i+1}</span><span class="module-copy"><strong>${m.title}</strong><span class="module-stat"><small>失分 ${s.lost}/${s.valid} 条</small><b>${R.pct(s.lost,s.valid)}</b></span></span></button>
      <div class="module-actions"><label class="include-label"><input type="checkbox" data-include="${m.id}" aria-label="安排讲评：${m.title}" ${excluded?'':'checked'}>讲评</label>${R.btn(R.icon('up'),'up','icon-only',`data-id="${m.id}" aria-label="上移${m.title}" ${i===0?'disabled':''}`)}${R.btn(R.icon('down'),'down','icon-only',`data-id="${m.id}" aria-label="下移${m.title}" ${i===R.ordered().length-1?'disabled':''}`)}</div>
    </article>`;
  }
  function objective(q){
    const s=R.stats(q.id),groups=R.groups(q.id);
    return `<section class="distribution"><div class="row between"><h3>失分学生写了什么</h3>${R.btn(R.icon('eye')+'看作答','evidence','small subtle',`data-q="${q.id}"`)}</div><span class="caption">${s.lost.length} 名失分学生为分母 · 点击一行查看名单</span>
      ${groups.map((g,i)=>`<button class="answer-row" data-action="answer-group" data-q="${q.id}" data-index="${i}"><span><span class="answer-word">${R.escape(g.answer)}</span><span class="bar-track"><span style="width:${g.rows.length/s.lost.length*100}%"></span></span></span><span class="num">${g.rows.length} 人</span><span class="num muted">${R.pct(g.rows.length,s.lost.length)}</span>${R.icon('chevron')}</button>`).join('')||'<p class="muted">没有失分作答。</p>'}
      <p class="caption" style="margin-top:10px">另有 ${s.correct} 人答对${s.unknown?`；${s.unknown} 人结果未知，不计入分母`:''}。相同作答文字归组，作答不直接等于错因。</p>${causeList(q)}</section>`;
  }
  function solution(q){
    const s=R.stats(q.id), names={done:'达成',independent:'独立失分',dependent:'受前一步影响',blank:'空白',unknown:'待核对'};
    return `<section class="distribution"><div class="row between"><h3>卡在哪个判定点</h3>${R.btn(R.icon('eye')+'看作答','evidence','small subtle',`data-q="${q.id}"`)}</div><span class="caption">按本小问逐点记录计数，不把连带结果算成独立错误</span>
      ${q.criteria.map((text,i)=>`<div class="criteria-line"><strong>${i+1}. ${R.escape(text)}</strong><div class="criteria-numbers">${Object.entries(names).map(([key,label])=>{const n=s.all.filter(r=>r.states[i]===key).length;return n?`<span>${label} <b class="num">${n}</b> 人</span>`:'';}).join('')}</div></div>`).join('')}
      ${s.unknown?`<div class="unavailable">${s.unknown} 人结果待核对。未当作零分，也未推断具体错因。</div>`:''}${causeList(q)}</section>`;
  }
  function causeList(q){const causes=R.causes(q.id);return `<div class="cause-list"><div class="row between"><h3>已保存的常见错因</h3>${R.badge('合成证据','accent')}</div>${causes.map(c=>`<button class="cause-line" data-action="cause" data-q="${q.id}" data-cause="${c.id}"><span>${R.escape(c.name)}</span><span class="muted num">${c.rows.length} 人</span>${R.icon('chevron')}</button>`).join('')||'<p class="caption" style="margin-top:8px">尚无已保存错因。可以先看作答，不能凭失分补造原因。</p>'}<p class="caption">人数按本题学生去重；不同错因的人数可能重叠。</p></div>`;}
  function notes(q){return `<section class="teacher-note"><label for="teacher-note">我的讲解</label><textarea id="teacher-note" data-note="${q.id}" maxlength="1000">${R.escape(R.note(q))}</textarea><div class="row"><span class="caption" id="note-state">只保存在本机原型，课堂可随时展开</span>${R.btn('还原示例讲解','restore-note','small subtle',`data-q="${q.id}"`)}</div></section>`;}
  function prepare(){
    const m=DEMO.modules.find(m=>m.id===R.state.module)||R.ordered()[0];
    if(!m.ids.includes(R.state.qid))R.state.qid=m.ids[0];
    const q=DEMO.questions[R.state.qid],s=R.stats(q.id);
    return `<div class="prepare-layout" data-screen-label="讲评编排"><aside class="module-column" aria-label="知识模块讲评顺序"><div class="section-title"><h2>讲评顺序</h2><select aria-label="模块排序" data-sort><option value="loss" ${(R.plan().sort||'loss')==='loss'?'selected':''}>失分优先</option><option value="chapter" ${R.plan().sort==='chapter'?'selected':''}>教材章序</option><option value="manual" ${R.plan().sort==='manual'?'selected':''} disabled>手动顺序</option></select><details class="help"><summary aria-label="查看模块统计与排序口径">${R.icon('info')}</summary><p>原型新增的编排规则：模块按“失分作答记录数 ÷ 已评分作答记录数”从高到低排列。一个学生做两小问计两条。未知结果不计零分；每个作答项只归入一个主模块。正式系统原有“按题型”排序规则保持不变。</p></details></div><div class="module-list">${R.ordered().map(moduleRow).join('')}</div><div class="module-footer"><span>可用上下按钮调整顺序</span><span>${R.included().length}/4 模块</span></div></aside>
      <section class="workspace-panel" aria-label="模块内的原题与证据"><div class="workspace-heading"><div class="row between"><h2>${m.title}</h2>${R.badge(m.chapter)}</div><p>${m.description}</p></div><nav class="question-tabs" aria-label="本模块作答项">${m.ids.map(id=>{const x=R.stats(id);return `<button data-action="question" data-q="${id}" class="${id===q.id?'active':''}" aria-pressed="${id===q.id}">${DEMO.questions[id].label}<span class="badge">${x.lost.length}/${x.valid.length} 人失分</span></button>`;}).join('')}</nav>
      <div class="question-toolbar"><h3>${q.label}</h3>${R.badge(q.type)}<span class="spacer"></span>${R.badge(`失分 ${s.lost.length}/${s.valid.length} 人 · ${R.pct(s.lost.length,s.valid.length)}`,'danger')}</div>
      <div class="evidence-main"><div class="question-and-data"><section><h3 style="margin-bottom:12px">原题${R.badge('合成题面')}</h3>${R.question(q,true)}</section>${q.type==='解答'?solution(q):objective(q)}</div>${notes(q)}</div></section></div>`;
  }
  function prepareFooter(){const ms=R.included(),qs=R.items(),parents=new Set(qs.map(q=>q.parent));return `<div class="summary">已安排 <b>${ms.length}</b> 个模块 · <b>${parents.size}</b> 道原题 · <b>${qs.length}</b> 个作答项<small>预计 ${ms.reduce((n,m)=>n+m.minutes,0)} 分钟 · 讲评顺序与讲解保存在本机原型</small></div><span class="spacer"></span>${R.btn('先看典型作答','walkthrough','',qs.length?'':'disabled')}${R.btn(R.icon('play')+'进入课堂讲评','start-lesson','primary',qs.length?'':'disabled')}`;}
  return {prepare,prepareFooter,objective,solution,causeList,notes};
})());
