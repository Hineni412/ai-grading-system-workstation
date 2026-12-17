const cfg=JSON.parse(document.getElementById('parent-scores').textContent);
const hist=cfg.hist, now=hist.at(-1), prev=hist.at(-2), currentId=cfg.s;
const exams=new Map(hist.map((e,j)=>[e.s,{...e,order:j}]));
const escaped=x=>String(x??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const week=s=>escaped(exams.get(s)?.label);
const order=s=>exams.get(s)?.order??-1;
const stamp=s=>s===currentId?'本次':week(s);
const $=(s,r=document)=>r.querySelector(s), many=(s,r=document)=>[...r.querySelectorAll(s)];
const grid=$('.qgrid'),paper=grid.parentElement;
let lp=null;

function mountReport(){
const all=many,h=hist;
const element=(tag,cn='',contents='')=>{let e=document.createElement(tag);e.className=cn;e.innerHTML=contents;return e};
function fold(node,label,content){
 if(!node)return;
 let f=element('details','more'),s=element('summary');
 s.textContent=label;node.before(f);f.append(s,...(content||[node]));return f
}
function prioritize(){
 const box=$('#qpanel .qdetail-box');if(!box||box.dataset.polished)return;
 box.dataset.polished='1';
 const shot=$('.shot-preview',box),head=$('.qd-head',box);
 if(shot&&head){
  let group=element('div','evidence');
  all('.shot-preview',box).forEach(s=>group.append(s));head.after(group)
 }
 const note=$('.qd-fb',box);if(note)fold(note,'查看本题分析')
}
if($('#qpanel'))new MutationObserver(prioritize).observe($('#qpanel'),{childList:true});
prioritize();
const shell=$('.summaryCard'),full=now.full;
const num=n=>n==null?'—':n;
const average=e=>e.avg==null?'—':e.avg.toFixed(1);
const fmt=v=>Math.round(v*10)/10;
function diff(v,u){
 v=fmt(v);return '<span class="'+(v>0?'rise':v<0?'fall':'even')+'">'+(v? (v>0?'↑ ':'↓ ')+Math.abs(v)+' '+u:'持平')+'</span>'
}
$('.score-change',shell).innerHTML=prev?prev.full===full?'较上次 '+diff(now.n-prev.n,'分'):'满分不同':'暂无对比';
$('.rank-change',shell).innerHTML=prev?.rank&&now.rank?'较上次 '+diff(prev.rank-now.rank,'名'):'暂无对比';
shell.insertAdjacentHTML('beforeend',` <div class="trend">
 <div class="lineHead"><h2>历次考试</h2><div class="toggle"><button aria-pressed="true">名次</button><button aria-pressed="false">分数</button></div></div>
 <div class="plot-wrap"><div class="plot"></div></div>
 <div class="values"></div>
 <div class="pending"></div></div>`);
let point=h.length-1,rankMode=h.every(e=>e.rank&&e.size);
const chart=$('.plot',shell),switches=all('.toggle button',shell);
function choose(j){
 point=j;
 let e=h[j];
 all('button',chart).forEach((b,k)=>b.setAttribute('aria-pressed',j===k));
 $('.values',shell).innerHTML=`<b>${escaped(e.title)}</b><span>${e.n} / ${e.full} 分</span><span>班均 ${average(e)}</span><span>${num(e.rank)}/${num(e.size)} 名</span>`;
}
function draw(){
 let size=Math.max(2,...h.map(e=>e.size||1));
 const width=Math.max(320,h.length*41);
 chart.style.minWidth=width+'px';
 const x=i=>(i+.5)*width/h.length,y=(v,i)=>rankMode?21+68*(v-1)/(size-1):21+68*(1-v/Math.max(1,h[i].full));
 const data=h.map(e=>rankMode?e.rank:e.n);
 const pts=data.map((v,j)=>x(j)+','+y(v,j)).join(' ');
 switches.forEach((b,j)=>b.setAttribute('aria-pressed',!!j!==rankMode));
 chart.innerHTML=`<svg viewBox="0 0 ${width} 99" role="img" aria-label="${rankMode?'班级名次，越靠上越前':'个人分数，虚线是班级均分'}">
 <path d="M18 21H${width-18} M18 55H${width-18} M18 89H${width-18}" stroke="#e5e9f1" stroke-dasharray="3 3"/>
 <defs><linearGradient id="fillChart" x2="0" y2="1"><stop stop-color="#606de0" stop-opacity=".16"/><stop offset="1" stop-color="#606de0" stop-opacity=".015"/></linearGradient></defs>
 <path d="M${pts} V96 H${x(0)}Z" fill="url(#fillChart)"/>
 ${rankMode||h.some(e=>e.avg==null)?'':'<polyline points="'+h.map((e,j)=>x(j)+','+y(e.avg,j)).join(' ')+'" fill="none" stroke="#909db4" stroke-width="1.6" stroke-dasharray="4 3"/>'}
 <polyline points="${pts}" fill="none" stroke="#4657c9" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"/>
 ${data.map((v,j)=>`<circle cx="${x(j)}" cy="${y(v,j)}" r="3.5" stroke="#4556c6" stroke-width="1.8" fill="${h[j].pending?'white':'#4556c6'}"/><text x="${x(j)}" y="${y(v,j)-9}" text-anchor="middle" stroke="white" stroke-width="3" fill="#303f92" paint-order="stroke" font-size="12" font-weight="650">${v}</text>`).join('')}</svg>
 <div class="points">${h.map((e,j)=>`<button aria-label="${escaped(e.title)}，${data[j]}${rankMode?'名':'分'}${e.pending?'，待复核':''}"><span>${week(e.s)}</span></button>`).join('')}</div>`;
 $('.pending',shell).textContent=[rankMode?'名次越靠上越前':h.some(e=>e.avg==null)?'':'虚线为班均',
  !rankMode&&h.some(e=>e.full!==full)?'按得分率绘制':'',
  h.some(e=>e.pending)?'空心点为待复核成绩':''].filter(Boolean).join('　·　');
 all('button',chart).forEach((b,j)=>b.onclick=()=>choose(j));
 choose(point);
 const area=chart.parentElement;
 area.scrollLeft=Math.max(0,area.scrollWidth*(point+.5)/h.length-area.clientWidth/2)
}
if(!rankMode)switches[0].disabled=true;
if(h.length<2)$('.trend',shell).hidden=true;
switches.forEach((b,j)=>b.onclick=()=>{rankMode=!j;draw()});draw();
const bar=$('.jump'),sections=[shell,paper],nav=all('button',bar);
nav[1].disabled=false;
const status=$('#report-details-loading');
if(status){
 status.textContent='正在读取原卷与学情…';
 grid.before(status)
}
function markNav(){
 let current=0;
 sections.forEach((s,j)=>{if(s&&s.getBoundingClientRect().top<=70)current=j});
 if(lp&&scrollY>0&&scrollY+innerHeight>=document.documentElement.scrollHeight-2)current=2;
 all('button',bar).forEach((b,j)=>b.setAttribute('aria-pressed',current===j))
}
all('button',bar).forEach((b,j)=>{
 b.onclick=()=>j?sections[j].scrollIntoView({block:'start'}):scrollTo(0,0)
});
addEventListener('scroll',markNav,{passive:true});markNav();
const count=all('.qcell:not(.full)',grid).length;
const only=element('button','filter','只看失分 '+count);
only.setAttribute('aria-pressed',false);
only.onclick=()=>{
 let on=grid.classList.toggle('filtered');
 only.setAttribute('aria-pressed',on);only.textContent=on?'显示全部 '+grid.children.length:'只看失分 '+count;
};
$('.v2-card-head',paper).append(only);
const legend=$('.plegend',paper);if(legend)grid.before(legend);
if(!count)only.hidden=true;
document.addEventListener('DOMContentLoaded',()=>{
 const extra=$('#parent-data');
 if(!extra)return;
 Object.assign(cfg,JSON.parse(extra.textContent));
 const appendix=$(':scope > .report-print-only',paper);
 if(appendix)$('.page > footer').before(appendix);
 lp=$('.lp');
 if(lp){sections.push(lp);nav[2].disabled=false}else nav[2].remove();
 let blurbs=[...paper.children].filter(n=>n.matches('.pstrength,.v2-list,.v2-fold'));
 const extras=all('.page>.card').filter(c=>$('.v2-ccard',c));
 blurbs=blurbs.filter(e=>e.children.length||e.textContent.trim());
 if(blurbs.length||extras.length){
  const f=element('details','more');f.append(element('summary','','本次分析与班级对照'),...blurbs,...extras);paper.append(f)
 }
 renderPortrait();
 mountLearning();
 markNav()
},{once:true});
}
mountReport();

function renderPortrait(){
  if(!lp)return;
  const esc=escaped, wrapper=$('.brief7',lp);
  const {semester:term,current}=JSON.parse(lp.dataset.views);
  const coords=(j,r)=>[180+Math.sin(Math.PI*j/3)*r,132-Math.cos(Math.PI*j/3)*r];
  const ring=r=>Array.from({length:6},(_,j)=>coords(j,r)).join(' ');
  const controls=many('.period7 button',wrapper);

  function update(single){
   const v=single?current:term;
   const axes=v.dimensions;
   const ds=axes.map(d=>({name:d.dimension,gap:d.comparison?.gap??null,status:single||!controls.length?'':d.comparison?.status}));
   const span=v.radar_span||Math.max(10,...ds.map(d=>Math.ceil(Math.abs(d.gap??0)/5)*5));
   const pts=ds.map((d,j)=>d.gap==null?null:coords(j,45*(1+d.gap/span)));
   const names=s=>ds.filter(d=>d.gap!=null&&d.status===s).map(d=>esc(d.name)).join('、');
   const sign=n=>n==null?'—':n>0?'+'+n:String(n);
   const outside=d=>d.status==='weak'?'#ae5221':d.status==='strong'?'#117556':'#4256b8';
   const desc=ds.map(d=>esc(d.name)+(d.gap==null?'可对照的数据不足':sign(d.gap)+' 个百分点')).join('，');
   const guides=[90,67.5,22.5].map(r=>`<polygon points="${ring(r)}" fill="${r===90?'#f7f9fe':'none'}" stroke="#dfe5f1"/>`).join('');
   const spokes=ds.map((_,i)=>`<path d="M180 132L${coords(i,90)}" stroke="#dce3ef"/>`).join('');
   const path=pts.map((pt,i)=>pt&&pts[(i+1)%6]?`<path d="M${pt}L${pts[(i+1)%6]}" fill="none" stroke="#5063c8" stroke-width="2.6"/>`:'').join('');
   const labels=ds.map((d,i)=>{
    const [x,y]=coords(i,i===0?119:i===3?115:108),[cx,cy]=pts[i]||[0,0];
    const dx=i%3===0?0:i<3?39:-39;
    return `${pts[i]?`<circle cx="${cx}" cy="${cy}" r="4.8" stroke="white" stroke-width="1.6" fill="${outside(d)}"/>`:''}
     <text x="${x+dx}" y="${y-3}" text-anchor="middle" font-size="14" fill="#35435e">${esc(d.name)}</text>
     <text x="${x+dx}" y="${y+15}" text-anchor="middle" font-size="15" font-weight="650" fill="${d.gap==null?'#8996a9':outside(d)}">${sign(d.gap)}</text>`
   }).join('');
   $('.figure7',wrapper).innerHTML=`<svg viewBox="0 -6 360 274" role="img" aria-label="${desc}">
    ${guides}${spokes}${pts.every(Boolean)?`<polygon points="${pts.join(' ')}" fill="#5063c8" fill-opacity=".14"/>`:''}
    <polygon points="${ring(45)}" stroke="#8491a8" stroke-width="1.7" stroke-dasharray="4 3" fill="none"/>
    ${path}${labels}</svg>`;
   const weak=names('weak'),strong=names('strong');
   const tips=[];
   if(weak)tips.push(`<div class="watch7"><b>需要关注</b><span>${weak}</span></div>`);
   if(strong)tips.push(`<div class="good7"><b>相对较好</b><span>${strong}</span></div>`);
   if(!tips.length&&!single&&controls.length&&ds.some(d=>d.status==='mixed'))tips.push('<p>暂未看出持续的强弱差异</p>');
   $('.read7',wrapper).innerHTML=tips.join('');
   const empty=ds.some(d=>d.gap==null);
   let key=$('.missing7',wrapper);
   if(empty&&!key)$('.figure7',wrapper).insertAdjacentHTML('afterend','<div class="missing7">— 表示可对照的数据不足</div>');
   $('.lp-print',lp).textContent=(single?'本次':'本学期')+' · 同题达成率差（百分点），虚线为同水平同学';
   if(!empty)key?.remove();
   controls.forEach((b,j)=>b.setAttribute('aria-pressed',!!j===single))
  }
  controls.forEach((b,i)=>b.onclick=()=>update(!!i));
  update(false);
}
