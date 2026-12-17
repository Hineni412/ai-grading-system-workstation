function mountProgress({frames,openButton,label}){
const list=cfg.gains;
if(!list.length)return;
const short=label;
for(const group of list){
 for(const field of ['before','now'])group[field]=group[field].map(e=>{
  const row=cfg.records[e.ref];
  return {...row,...e,pending:exams.get(row.s)?.pending,w:week(row.s)}
 })
}
const where=r=>'第 '+short(r.q)+' 题'+(r.index?' · 第 '+r.index+' 步':'');
const uniq=a=>[...new Set(a)];
const isNow=r=>r.s===cfg.s;
const box=document.createElement('section');
box.className='gains6 learn3';
box.setAttribute('aria-labelledby','title6');
function previous(g){
 const weeks=uniq(g.before.map(e=>e.s)).sort((a,b)=>order(a)-order(b)).map(week);
 return weeks.length===1?weeks[0]+'同卷 '+g.before.length+' 问失分':
  weeks.join('、')+'共 '+g.before.length+' 问失分'
}
function summary(g,j){
 const now=g.now[0];
 return `<details class="item6" data-id="${j}"><summary>
  <span class="topic6"><b>${escaped(g.name)}</b><span>这次做对了</span></span>
  <span class="route6"><span>${previous(g)}</span>
  <span>${g.now.length===1?where(now):'本次 '+g.now.length+' 问完成这一步'}</span></span>
  <span class="action6"><span>${now.teacher?'老师已确认':'有步骤记录'}</span><b>前后原卷对照<i class="chev4"></i></b></span>
 </summary><div class="body6"></div></details>`
}
box.innerHTML=`<div class="lineHead"><h2 id="title6"><svg viewBox="0 0 24 24" width="21" height="21" aria-hidden="true"><path d="M3 17 10 10l4 4 7-9m-7 0h7v7" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="2.4"/></svg>本次进步</h2><span>${list[0].now[0].w}</span></div>
 ${list.map(summary).join('')}`;
$('.exam').prepend(box);
const goto=document.createElement('button');
goto.className='jump6';
goto.innerHTML=`<b>本次进步</b><span>${escaped(list[0].name)}${list.length>1?' 等 '+list.length+' 项':''}</span><i>›</i>`;
$('.numbers')?.after(goto);
goto.onclick=()=>{box.scrollIntoView({block:'start'});$('summary',box).focus({preventScroll:true})};
function choose(rows,selected,field){
 if(rows.length<2)return '';
 const across=uniq(rows.map(r=>r.s)).length>1;
 return `<div class="select5 choices6"><span>${field==='now'?'本次':'此前'}</span>${rows.map((r,i)=>`<button data-pick="${field}" data-idx="${i}" aria-pressed="${selected===i}">${across?r.w+' · ':''}第 ${short(r.q)} 题</button>`).join('')}</div>`
}
function piece(r){
 const now=isNow(r),title=r.w;
 const status=now?'这一步做对了':'这一步失分';
 const entry=openButton(r);
 const el=document.createElement('article');
 el.className='piece5 '+(now?'now6':'then6');
 el.innerHTML=`<div class="bar5"><b>${title}</b><span>第 ${short(r.q)} 题</span><strong>${r.n} / ${r.m} 分</strong></div>
 <div class="result6">${r.index?'第 '+r.index+' 步'+(now?'做对了':'失分'):status}</div>
 <div class="frames5">${frames(r)}</div>
 ${r.note?`<div class="note6">${escaped(r.note)}</div>`:''}
 <div class="end6"><span>${r.pending?'该场成绩待复核':r.teacher?'老师已确认':''}</span>${entry}</div>`;
 for(const img of el.querySelectorAll('img')){
  img.addEventListener('error',()=>{
   const slot=img.closest('.scan5');
   const button=document.createElement('button');
   button.className='retry5';button.textContent='重新加载原卷';
   const original=slot.firstElementChild;
   button.onclick=()=>{slot.replaceChildren(original);img.src=img.getAttribute('src')};
   slot.replaceChildren(button)
  })
 }
 return el
}
function open(el){
 const body=$('.body6',el);
 if(body.firstElementChild)return;
 const g=list[+el.dataset.id],active={now:0,before:0};
 body.innerHTML=`<div class="choicesWrap6">${choose(g.before,0,'before')}${choose(g.now,0,'now')}</div>
 <div class="compareHead5"><span>小问得分 · 点原卷可放大</span><button data-layout6 aria-pressed="false">并排看</button></div>
 <div class="pair5 pair6"></div>`;
 const pair=$('.pair6',body);
 pair.append(piece(g.before[0]),piece(g.now[0]));
 body.addEventListener('click',ev=>{
  const pick=ev.target.closest('button[data-pick]');
  if(pick){
   const field=pick.dataset.pick,i=+pick.dataset.idx;
   if(i===active[field])return;
   active[field]=i;
   for(const btn of pick.parentElement.querySelectorAll('button'))btn.setAttribute('aria-pressed',btn===pick);
   $(field==='now'?'.now6':'.then6',pair).replaceWith(piece(g[field][i]));
   return
  }
  const layout=ev.target.closest('[data-layout6]');
  if(layout){
   const wide=pair.classList.toggle('split5');
   layout.setAttribute('aria-pressed',wide);layout.textContent=wide?'上下看':'并排看'
  }
 })
}
box.addEventListener('toggle',ev=>{
 const el=ev.target;
 if(!el.matches('.item6[open]'))return;
 for(const other of box.querySelectorAll('.item6[open]'))if(other!==el)other.open=false;
 open(el);
 requestAnimationFrame(()=>{
  const y=el.getBoundingClientRect().top;
  if(el.open&&(y<49||y>window.innerHeight*.3))el.scrollIntoView({block:'start'})
 })
},true);
}
