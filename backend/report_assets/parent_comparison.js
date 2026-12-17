function mountReview(ctx){
 const {frames,openButton,loss,all,records,hist,week,ref,escaped,label,blank,lost,first,hint,skillName,topicName,unique,count,stepRows,details,route,evidence,sum}=ctx;
 const cache=new Map();
 const later=r=>r.s===currentId;
 const cleanWeek=r=>stamp(r.s);
 const matched=(r,k)=>((r.sameStep||{})[k]||[]).map(x=>records[x]).filter(Boolean);
 const primary=r=>r.skills.find(k=>matched(r,k).length)||r.skills[0];
 const bucket=r=>primary(r)?'step:'+primary(r):ref(r);
 const cell=r=>label(r.q);
 const note=r=>hist.find(x=>x.s===r.s)?.pending?' · 待复核':'';
 function probe(r,k){
  const z=k?r.work?.find(v=>v.keys.includes(k)):r.work?.[0];
  const name=r.types.map(topicName).join('、');
  const why=z?.note||z?.causes.join('、')||'';
  return `<article class="piece5 ${later(r)?'recent5':'past5'}">
   <div class="bar5"><b>${cleanWeek(r)}</b><span>第 ${cell(r)} 题${note(r)}</span><strong>${r.n} / ${r.m} 分</strong></div>
   ${name?`<div class="type5">${name}</div>`:''}
   <div class="frames5">${frames(r)}</div>
   ${z?`<div class="reason5"><span>第 ${z.index} 步</span>${escaped(why)||(k?skillName(k):'')}</div>`:''}
   <div class="full5">${openButton(r)}</div>
   </article>`
 }
 function makeGroup(code,rows,filter){
  const k=primary(rows[0]);
  const previous=unique(rows.flatMap(r=>matched(r,k))).sort((a,b)=>order(b.s)-order(a.s));
  const weeks=unique(previous.map(r=>r.s)).sort((a,b)=>order(a)-order(b)).map(week);
  const pts=sum(rows.map(r=>filter?r.loss[filter]:r.m-r.n));

  const name=k?skillName(k):hint(rows[0]);
  return {code,rows,k,previous,weeks,pts,name,cur:0,past:0,wide:false}
 }
 function summary(g){
  const {rows,previous,k,weeks,name,pts}=g,paired=previous.length>0;
  const status=paired?weeks.join('、')+'也在这一步失分':k?'此前未记录到同一卡点':'具体卡点待确认';
  const info=rows.length>1?'第 '+rows.map(cell).join('、')+' 题':first(rows[0])?'第 '+first(rows[0]).index+' 步':'';
  const id=rows.length>1?rows.length+' 问':cell(rows[0]);
  const text=rows.length>1||!paired?info:'';
  return `<details class="case5 ${paired?'again5':''}" data-case="${escaped(g.code)}">
   <summary>
    <span class="title5"><span class="n5">${id}</span><b>${name}</b><strong>−${pts} 分</strong></span>
    ${rows.length>1?`<span class="questions5">${info}</span>`:''}
    <span class="state5"><span>${paired?'<i aria-hidden="true">↺</i>':rows.length===1&&text?text+' · ':''}${status}</span>
     <span class="open5">${paired?'原卷对照':'看批改'}<i class="chev4"></i></span></span>
   </summary><div class="caseBody5"></div></details>`
 }
 function chooser(rows,index,id){
  if(rows.length<2)return '';
  return `<div class="select5"><span>${id==='cur'?'本次':'此前'}</span>${rows.map((r,j)=>
   `<button data-choose="${id}" data-pos="${j}" aria-pressed="${index===j}">${id==='cur'?'':week(r.s)+' · '}${cell(r)}</button>`
  ).join('')}</div>`
 }
 function render(el,g){
  const {rows,cur,previous,past,k,wide}=g;
  const now=rows[cur],then=previous[past];
  const $=s=>el.querySelector(s);
  const body=$('.caseBody5');
  if(!body.firstElementChild){
   body.innerHTML=`<div class="choose5"></div>
    ${then?`<div class="compareHead5"><span>原卷对照 · 点图放大</span><button data-wide aria-pressed="false">并排看</button></div>`:''}
    <div class="pair5"></div><div class="more5"></div>`;
  }
  $('.choose5').innerHTML=chooser(rows,cur,'cur')+chooser(previous,past,'past');
  const wrap=$('.pair5');
  const fill=(r,cls)=>{
   const prev=wrap.querySelector(cls);
   if(prev?.dataset.which===ref(r))return;
   const temp=document.createElement('template');
   temp.innerHTML=probe(r,k);
   const card=temp.content.firstElementChild;
   card.dataset.which=ref(r);
   for(const img of card.querySelectorAll('img')){
    img.addEventListener('error',()=>{
      const spot=img.closest('.scan5');
      spot.innerHTML='<div class="missing5">原卷暂时未加载</div>';
      const retry=document.createElement('button');retry.textContent='重新加载';retry.className='retry5';
      retry.onclick=()=>{delete card.dataset.which;render(el,g)};
      spot.append(retry)
    })
   }
   if(prev)prev.replaceWith(card);else wrap.append(card)
  };
  fill(now,'.recent5');
  if(then)fill(then,'.past5');
  const more=$('.more5');
  const topicRows=all.filter(r=>r.s!==currentId&&!previous.includes(r)&&r.types.some(t=>now.types.includes(t)));
  const breakdown=stepRows(now);
  const action=`<button class="trace5" ${route('question',ref(now))}>查看这道题的错因追溯 ›</button>`;
  more.innerHTML=(breakdown?details('本次扣分明细',breakdown):'')+
   (topicRows.length?details('同题型的其他记录 · '+count(topicRows,'s')+' 场','<div class="lsub">题型相同，未确认是同一卡点。</div>'+topicRows.map(evidence).join('')):'')+
   (now.skills.length||now.causes.length||now.types.length?action:'');
  wrap.classList.toggle('split5',wide)
 }
 function entries(rows,filter){
  cache.clear();
  for(const code of unique(rows.map(bucket))){
   cache.set(code,makeGroup(code,rows.filter(r=>bucket(r)===code),filter))
  }
  return [...cache.values()].sort((a,b)=>+!!b.previous.length-+!!a.previous.length||b.pts-a.pts).map(summary)
 }
 loss.addEventListener('toggle',e=>{
  const el=e.target;
  if(!el.matches('details.case5[open]')||!el.isConnected)return;
  const g=cache.get(el.dataset.case);if(!g)return;
  const pos=el.getBoundingClientRect().top;
  for(const other of loss.querySelectorAll('details.case5[open]'))if(el!==other)other.open=false;
  render(el,g);
  requestAnimationFrame(()=>{
   const y=el.getBoundingClientRect().top;
   if(el.open&&el.isConnected&&(y<47||y>window.innerHeight*.27||pos!==y))scrollBy(0,y-54)
  })
 },true);
 loss.addEventListener('click',e=>{
  const b=e.target.closest('button[data-choose],button[data-wide]');
  if(!b)return;
  const el=b.closest('.case5'),g=cache.get(el.dataset.case);
  if(b.hasAttribute('data-wide')){
   g.wide=!g.wide;b.setAttribute('aria-pressed',g.wide);
   b.textContent=g.wide?'上下看':'并排看';
   el.querySelector('.pair5').classList.toggle('split5',g.wide)
  }else{
   const id=b.dataset.choose;
   g[id]=+b.dataset.pos;render(el,g);
   el.querySelector('[data-choose="'+id+'"][aria-pressed=true]').focus({preventScroll:true})
  }
 });
 return {entries}
}
