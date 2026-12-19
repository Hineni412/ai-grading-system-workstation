function mountTopicSummary(ctx){
 const {lp,topics,skills,hist,week,escaped,blank,lost,by,unique,count,sum,evidence,skillName,topicName}=ctx;
 const imported=r=>exams.get(r.s)?.imported;
 const missed=r=>lost(r)&&!blank(r);
 if(!lp)return;
 const group=(rows,key)=>unique(rows.map(r=>r[key])).map(v=>rows.filter(r=>r[key]===v));
 const weekTags=rs=>unique(rs.map(r=>r.s)).sort((a,b)=>order(a)-order(b)).map(week).join('、');
 const items=Object.create(null);
 for(const [key,t] of Object.entries(topics)){
  const rows=by('types',key),losses=rows.filter(lost),work=losses.filter(missed);
  const steps=unique(work.flatMap(r=>r.skills)).map(k=>{
   const hits=by('skills',k,work);
   return {k,hits,n:count(hits,'s'),local:hits.every(r=>r.local.includes(k)),specific:hits.some(r=>r.causes.length)}
  }).sort((a,b)=>b.n-a.n||b.hits.length-a.hits.length||order(b.hits[0].s)-order(a.hits[0].s)||+b.specific-+a.specific);
  const sessions=group(rows,'s').reverse().map(rs=>{
   const n=sum(rs.map(r=>r.n)),m=sum(rs.map(r=>r.m));
   const state=rs.every(blank)?'empty':n===m?'pass':n===0?'fail':'part';
   return {w:week(rs[0].s),s:rs[0].s,state,n,m}
  });
  const n=count(losses,'s'),top=steps[0];
  const repeated=t.status==='repeat'&&n>=2;
  const improved=t.status==='fixed';
  const rank=[+(!!top),+(top?.n>1),+losses.some(r=>r.s===currentId),+work.some(r=>r.causes.length),
    n,+(t.state==='weak'),order(work[0]?.s),top?.hits.length||0];
  items[key]={key,rows,losses,steps,top,sessions,n,repeated,improved,rank}
 }
 function ordered(a,b){
  for(let j=0;j<a.rank.length;j++)if(a.rank[j]!==b.rank[j])return b.rank[j]-a.rank[j];
  return 0
 }
 const list=Object.values(items).sort(ordered);
 const main=list.filter(it=>it.repeated);
 const improved=list.filter(it=>it.improved);
 const other=list.filter(it=>!it.repeated&&!it.improved&&it.steps.length);
 const share=it=>it.improved?'最近全对':it.n+' 场失分';
 const badge=(name,cls='')=>`<span class="tag4 ${cls}">${name}</span>`;
 function strip(it){
  return `<span class="strips4">${it.sessions.map(e=>{
   const pending=hist.find(x=>x.s===e.s)?.pending;
   const text=e.state==='empty'?'未答':e.n+'<small>/'+e.m+'</small>';
   return `<span class="week4 ${e.state}4" title="${e.w}${pending?' · 待复核':''}"><span>${e.w}${pending?'*':''}</span><b>${text}</b></span>`
  }).join('')}</span>`
 }
 function line(it){
  const t=it.top;
  if(!t){
   const reason=it.losses.every(blank)?'未作答':it.losses.every(imported)?'仅有成绩':'暂无步骤记录';
   return `<span class="quiet4">${reason}</span>`
  }
  const lead=it.improved?'曾卡在':t.local?'局部失误':'卡点';
  const times=it.improved||it.n===1?weekTags(t.hits):'其中 '+t.n+' 场';
  return `<span class="keyStep4">${badge(lead)}<span>${skillName(t.k)}</span><small>${times}</small></span>`
 }
 function fold(title,inside,css=''){
  return `<details class="fold4 ${css}"><summary>${title}<i class="chev4"></i></summary>${inside}</details>`
 }
 function causeName(h){
  const found=unique(h.hits.flatMap(r=>(r.work||[]).filter(z=>z.keys.includes(h.k)).flatMap(z=>z.causes)));
  const direct=h.hits.filter(r=>r.skills.length===1&&r.work?.length===1).flatMap(r=>r.causes.filter(c=>skills[h.k].mechanisms[c]));
  return unique(found.concat(direct)).map(escaped).join('、')
 }
 function traced(it){
  if(!it.steps.length){
   return it.losses.every(imported)?'':`<div class="muted4">${it.losses.every(blank)?'未作答，无法判断错因。':'没有足够的步骤记录来判断错因。'}</div>`
  }
  if(it.steps.length===1){
   const {hits,local}=it.top;
   const why=causeName(it.top)||(local?'局部失误，具体原因待确认':'能定位到步骤，具体错因还不能确定。');
   return `<section class="causes4"><div class="past4"><h4>错因追溯</h4><span>${weekTags(hits)} · ${hits.length} 问</span></div><div class="oneCause4">${why}</div></section>`
  }
  const lines=it.steps.map(h=>{
   const why=causeName(h);
   const descriptor=h.n>1?h.n+' 场':h.hits.length>1?'同卷 '+h.hits.length+' 问':'';
   return `<div class="trace4">
      <div><b>${skillName(h.k)}</b><span>${descriptor}</span></div>
      <p>${weekTags(h.hits)} · ${why||(h.local?'局部失误，原因待确认':'具体错因待确认')}</p>
    </div>`
  });
  return `<section class="causes4"><h4>错因追溯</h4>${lines.slice(0,2).join('')}
    ${lines.length>2?fold('另有 '+(lines.length-2)+' 个卡点',lines.slice(2).join('')):''}</section>`
 }
 function proofLine(r){
  const info=(r.work||[]).map(z=>{
   const text=z.note||z.keys.map(k=>skills[k].name).join('、')||z.causes.join('、');
   if(!text)return '';
   return `<div class="note4"><span>第 ${z.index} 步</span><span>${escaped(text)}</span></div>`
  }).join('');
  return `<div class="mark4">${evidence(r)}${missed(r)?info:''}</div>`
 }
 function otherTopics(it){
  const related=it.steps.map(h=>{
   const outside=by('skills',h.k).filter(r=>missed(r)&&!r.types.includes(it.key)&&r.types.length);
   if(!outside.length)return '';
   return `<div class="related4"><b>${skillName(h.k)}</b>${outside.map(r=>`<div>${r.types.map(topicName).join('、')}</div>${proofLine(r)}`).join('')}</div>`
  }).join('');
  return related?fold('同一步还在哪些题型失分',related):''
 }
 function earlier(it){
  const step=it.top&&skills[it.top.k];
  if(!step?.parents.length)return '';
  const lines=step.parents.map(a=>`<div class="prior4"><span>${escaped(a.name)}</span><small>做对 ${a.met} 问 · 失分 ${a.lost} 问</small></div>`);
  return fold('相关前置步骤',`<div class="muted4">与「${skillName(it.top.k)}」相关，仅供核对。</div>${lines.join('')}`)
 }
 function detail(key){
  const it=items[key];
  return `<div class="inside4">${traced(it)}<div class="past4"><h4>历次原卷与批改</h4><span>${it.rows.length} 问</span></div>
   <div class="proofs4">${it.rows.map(proofLine).join('')}</div>
   ${otherTopics(it)}${earlier(it)}</div>`
 }
 function entry(it){
  return `<details class="entry4"><summary>
    <span class="head4"><b>${topicName(it.key)}</b><span class="${it.improved?'fixed4':''}">${share(it)}</span><i class="chev4"></i></span>
    ${line(it)}${strip(it)}
    </summary>${detail(it.key)}</details>`
 }
 function extra(heading,arr){
  if(!arr.length)return '';
  return fold(`<span>${heading}</span><span class="number4">${arr.length} 个</span>`,arr.map(entry).join(''),'extra4')
 }
 const panel=document.createElement('section');
 panel.className='combined4';
 const lead=main.length?main.slice(0,3):other.slice(0,3);
 panel.innerHTML=`<div class="intro4"><h2>${main.length?'反复失分的题型':'题型与卡点'}</h2><span>本学期 · ${hist.length} 场</span></div>
 <div class="legend4"><span><i class="pass4"></i>全对</span><span><i class="part4"></i>部分得分</span><span><i class="fail4"></i>零分</span>${hist.some(h=>h.pending)?'<span>* 待复核</span>':''}</div>
 ${lead.map(entry).join('')}
 ${extra('其余反复失分题型',main.slice(3))}
 ${extra('其他题型的卡点',main.length?other:other.slice(3))}
 ${extra('最近一次已全对',improved)}
 ${!main.length&&!other.length?'<div class="muted4">本学期暂无可定位的失分卡点。</div>':''}`;
 if(main.length||other.length||improved.length){
  lp.classList.add('combinedView4');
  lp.prepend(panel);
  document.querySelectorAll('.page>.card:not(.recurring)').forEach(b=>{if(b.querySelector('.v2-wcard,.v2-fixed-line'))b.hidden=true})
 }

 panel.addEventListener('click',ev=>{
  const btn=ev.target.closest('summary');
  if(!btn)return;
  const el=btn.parentElement;
  if(!el.classList.contains('entry4'))return;
  if(!el.open){
   const top=btn.getBoundingClientRect().top;
   for(const prev of panel.querySelectorAll('.entry4[open]'))if(prev!==el)prev.open=false;
   requestAnimationFrame(()=>{
    if(!el.open)return;
    const current=btn.getBoundingClientRect().top;
    const target=Math.max(51,Math.min(top,window.innerHeight*.24));
    if(current<48||current>window.innerHeight*.35||current!==top)scrollBy(0,current-target)
   })
  }
 });
 return {detail,meta:k=>items[k].sessions.length+' 场考过 · '+share(items[k])}
};
