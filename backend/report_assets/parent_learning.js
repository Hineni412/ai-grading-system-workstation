function mountLearning(){
const {skills,topics,records}=cfg;
const templateMap=new Map(many('template[data-q]').map(t=>[t.dataset.q,t]));
function unavailable(r){
 return exams.get(r.s)?.imported?'仅成绩':'暂无原卷';
}
function openAttrs(r){
 return r.open&&templateMap.has(r.open)?'data-open-q="'+escaped(r.open)+'" data-open-ctx="'+escaped(r.open)+'"':'disabled';
}
function openButton(r){
 return r.open?'<button class="link5" '+openAttrs(r)+'>完整批改 ›</button>':'<span class="no5">'+unavailable(r)+'</span>';
}
function frames(r){
 const template=templateMap.get(r.open);
 const ids=template?unique(many('[data-shot-group]',template.content).map(n=>n.dataset.shotGroup)):[];
 const imgs=ids.flatMap(id=>{
  const source=document.getElementById(id);
  if(!source?.hasAttribute('data-shot-source'))return [];
  return many('.shot-frame',source).map(node=>{
   const frame=node.cloneNode(true);
   for(const img of many('img[data-src]',frame)){
    img.src=img.dataset.src;img.removeAttribute('data-src')
   }
   return '<div class="shot scan5"><button class="shot-enlarge" aria-label="放大'+stamp(r.s)+'第 '+label(r.q)+' 题原卷">'+frame.outerHTML+'</button></div>'
  })
 });
 return imgs.join('')||'<div class="missing5">'+unavailable(r)+'</div>'
}
const unique=a=>[...new Set(a)],count=(list,field)=>unique(list.map(r=>r[field])).length;
const sum=a=>Math.round(a.reduce((x,y)=>x+y,0)*100)/100;
const label=q=>escaped(q).replace(/^Q(\d+)(?:\(P(\d+)\))?$/,(a,n,k)=>n+(k?'（'+k+'）':''));
const ref=r=>r.s+':'+r.q,lost=r=>r.n<r.m,blank=r=>r.status==='blank'||r.unknown==='blank';
const gridOrder=many('.qgrid .qcell').map(c=>c.dataset.q);
const all=Object.values(records).sort((a,b)=>order(b.s)-order(a.s)||a.q.localeCompare(b.q,'zh',{numeric:true}));
const exam=gridOrder.map(q=>records[currentId+':'+q]).filter(Boolean),wrong=exam.filter(lost);

const by=(field,k,ls=all)=>ls.filter(r=>r[field].includes(k));
const route=(kind,k='')=>`data-show="${kind}" data-key="${escaped(k)}"`;
const sub=(text)=>`<div class="lsub">${text}</div>`;
const block=(name,body)=>body?`<section class="unit3"><h4>${name}</h4>${body}</section>`:'';
const details=(name,body)=>`<details class="more"><summary>${name}</summary>${body}</details>`;
const compact=(rows,n=3)=>rows.slice(0,n).join('')+(rows.length>n?details('其余 '+(rows.length-n)+' 项',rows.slice(n).join('')):'');
const row=(attrs,name,right='',desc='')=>`<button class="action3" ${attrs}><span><b>${name}</b>${desc?sub(desc):''}</span><span class="side3">${right}</span></button>`;
const lossNames={independent:'解题步骤',local:'局部失误',carried:'连带扣分',blank:'未作答',uncertain:'其他扣分'};
const first=r=>r.steps.find(x=>x.state==='independent');
const skillName=k=>escaped(skills[k]?.name);
const topicName=k=>escaped(topics[k]?.name);
const hint=r=>blank(r)?'未作答':r.skills.length?skillName(r.skills[0]):escaped(r.causes[0]||'查看批改');
function stepRows(r){
 return r.steps.filter(z=>z.loss>0).map(z=>{
  const text=z.state==='carried'?'前一步出错，连带扣分':z.state==='independent'?(z.causes.map(escaped).join('、')||(z.local?'局部失误':'步骤失分')):'其他扣分';
  return `<div class="step3"><span>第 ${z.index} 步</span><b>${text}</b><span>−${z.loss} 分</span></div>`
 }).join('')
}
const skFlag=k=>{
 const a=skills[k];
 if(a.status==='improved')return '已有改善';
 if(a.status==='repeat')return '跨场失分';
 if(a.status==='multiple')return '同卷多次';
 return '单次记录'
};
const skOrder=k=>['repeat','multiple','once','improved'].indexOf(skills[k].status);
const sorted=ls=>[...ls].sort((a,b)=>skOrder(a)-skOrder(b)||by('skills',b).length-by('skills',a).length||order(by('skills',b)[0].s)-order(by('skills',a)[0].s));
const traceLinks=ls=>sorted(unique(ls.flatMap(r=>r.skills))).map(k=>{
 const hit=by('skills',k);
 return row(route('skill',k),skillName(k),skFlag(k),count(hit,'s')+' 场 · '+hit.length+' 问失分')
});
function evidence(r){
 const imp=!r.open,note=hist.find(e=>e.s===r.s)?.pending;
 const sum=r.m!=null?(blank(r)?'未作答':r.n+' / '+r.m+' 分'):'';
 return `<button class="proof3" ${openAttrs(r)}>
 <span>${stamp(r.s)} · 第 ${label(r.q)} 题${note?'<small>待复核</small>':''}</span><span>${sum}</span><b>${imp?unavailable(r):'原卷 ›'}</b></button>`
}
const proofs=ls=>ls.map(evidence).join('');
const relatedTopics=ls=>unique(ls.flatMap(r=>r.types)).map(k=>topicLink(k));
const loss=document.createElement('section');
loss.className='learn3 loss3';$('.qgrid',paper).after(loss);
let filter='';
const review=mountReview({frames,openButton,loss,all,by,records,hist,exam,week,ref,escaped,label,
 blank,lost,first,hint,skillName,topicName,unique,count,stepRows,details,route,evidence,sum,compact});
function showLoss(){
 const totals=Object.keys(lossNames).map(k=>[k,sum(wrong.map(r=>r.loss[k]||0))]).filter(v=>v[1]);
 const selected=wrong.filter(r=>!filter||r.loss[filter]),rows=selected.filter(r=>!blank(r)),blanks=selected.filter(blank);
 const cases=review.entries(rows,filter);
 loss.innerHTML=`<div class="lineHead"><h2>错题分析</h2><span>${wrong.length} 问失分　共扣 ${sum(wrong.map(r=>r.m-r.n))} 分</span></div>
 <div class="bar3" aria-hidden="true">${totals.map(([k,n])=>`<i class="${k}3" style="flex:${n}"></i>`).join('')}</div>
 <div class="legend3">${totals.map(([k,n])=>`<button class="${k}3" data-filter="${k}" aria-pressed="${filter===k}"><i></i>${lossNames[k]} <b>${n}</b></button>`).join('')}</div>
 ${filter?sub(({local:'只标出这一步的操作失误。',independent:'能单独定位的步骤失分。',carried:'受前一步影响，未重复计作卡点。',blank:'未作答的题单列，不判断错因。',uncertain:'按小问计分，暂时无法确定这部分的错因。'})[filter]+'　再点取消筛选'):''}
 ${compact(cases)}
 ${blanks.length?filter==='blank'?proofs(blanks):details('未作答 · '+blanks.length+' 问',proofs(blanks)):''}`;
}
if(wrong.length)showLoss();else loss.remove();
function topicLink(k){
 const t=topics[k],miss=t.series.filter(s=>s[1]!=='full').length;
 return row(route('topic',k),topicName(k),t.status==='fixed'?'最近全对':miss?miss+' 场失分':'查看')
}
const combined=mountTopicSummary({
 lp,all,topics,skills,hist,week,stamp,ref,escaped,blank,lost,by,unique,count,sum,evidence,label,skillName,topicName
});
const layer=document.createElement('div');
layer.className='layer3 learn3';layer.hidden=true;
layer.innerHTML=`<div class="sheet3" role="dialog" aria-modal="true" aria-labelledby="heading3"><div class="rail3"><button data-back>‹ 返回</button><b id="heading3"></b><button data-exit>关闭</button></div><div class="scroll3"></div></div>`;
document.body.append(layer);
const inner=$('.scroll3',layer),stack=[];
let origin=null;
function inspect(kind,key){
 let title='',meta='',html='',head='';
 if(kind==='question'){
  const r=records[key],direct=first(r);
  title='第 '+label(r.q)+' 题';head=hint(r);
  meta='得 '+r.n+' / '+r.m+' 分'+(direct?'　·　第 '+direct.index+' 步出错':'');
  html=evidence(r)+block('这道题怎么扣分',stepRows(r))+block('卡点追溯',traceLinks([r]).join(''))+
    block('同类失误',r.causes.map(name=>{
     const ls=by('causes',name);
     return ls.length>1?row(route('cause',name),escaped(name),ls.length+' 问'):''
    }).join(''))+block('相关题型',relatedTopics([r]).join(''))
 }else if(kind==='topic'&&combined){
  title='题型与卡点';head=topicName(key);
  meta=combined.meta(key);
  html=combined.detail(key)
 }else if(kind==='skill'){
  const t=skills[key],rs=by('skills',key);
  title='卡点追溯';head=skillName(key);
  meta=skFlag(key)+' · '+count(rs,'s')+' 场 '+rs.length+' 问失分'+(t.met?' · 做对过 '+t.met+' 问':'');
  const before=t.parents.map(a=>{
   const text='做对 '+a.met+' 问 · 失分 '+a.lost+' 问'+(a.shared?' · 同问失分 '+a.shared+' 次':'');
   return skills[a.key]?row(route('skill',a.key),escaped(a.name),'追溯',text):`<div class="single3">${escaped(a.name)}${sub(text)}</div>`
  });
  const missing=t.missing.length?details('未考查或证据不足 · '+t.missing.length+' 项',sub(t.missing.map(escaped).join('、'))):'';
  const causes=Object.entries(t.mechanisms||{}).map(([name,n])=>{
   const match=by('causes',name,rs);
   return match.length?row(route('cause',name),escaped(name),'同类记录',n+' 问出现'):`<div class="single3">${escaped(name)} · ${n} 问</div>`
  });
  html=block('相关错因',causes.join('')||sub('能定位到步骤，具体错因还不能确定。'))+block('失分原题',proofs(rs))+
   (t.later&&records[t.later]?block('后来做对',evidence(records[t.later])):'')+
   block('相关的前置步骤',(before.length?sub('可回看这些步骤，不能据此判定错因。')+compact(before):'')+missing)+
   block('涉及题型',compact(relatedTopics(rs)))
 }else{
  const rs=by('causes',key,kind==='here'?exam:all);
  title='错因追溯';head=escaped(key);meta=count(rs,'s')+' 场 · '+rs.length+' 问'+(kind==='here'?' · 仅看本次':'');
  html=block('涉及的卡点',compact(traceLinks(rs)))+block('失分原题',proofs(rs))+block('相关题型',compact(relatedTopics(rs)))
 }
 $('#heading3').textContent=title;
 $('[data-back]',layer).style.visibility=stack.length>1?'visible':'hidden';
 inner.innerHTML=`<h3>${head}</h3>${sub(meta)}${html}`;
 inner.scrollTop=0;
 $('[data-exit]',layer).focus({preventScroll:true})
}
const over=()=>!!$('.psheet:not([hidden]),dialog[open]');
function exit(back){
 if(back&&stack.length>1){
  stack.pop();
  const prev=stack.at(-1);
  inspect(prev.kind,prev.key);
  inner.scrollTop=prev.y;
  return
 }
 stack.length=0;layer.hidden=true;
 document.documentElement.classList.remove('inspect3');
 origin?.focus({preventScroll:true})
}
document.addEventListener('click',e=>{
 if(e.target===layer||e.target.closest('[data-exit]'))return exit(false);
 if(e.target.closest('[data-back]'))return exit(true);
 const b=e.target.closest('.learn3 [data-show],.learn3 [data-filter]');
 if(!b)return;
 const a=b.dataset;
 if(a.show){
  if(!stack.length){
   origin=b;layer.hidden=false;document.documentElement.classList.add('inspect3')
  }else stack.at(-1).y=inner.scrollTop;
  const prev=stack.findIndex(x=>x.kind===a.show&&x.key===a.key);
  if(prev!==-1)stack.splice(prev);
  stack.push({kind:a.show,key:a.key,y:0});
  inspect(a.show,a.key);
  return
 }
 if(a.filter){filter=filter===a.filter?'':a.filter;showLoss();$('.legend3 [data-filter="'+a.filter+'"]',loss)?.focus({preventScroll:true})}
});
document.addEventListener('keydown',e=>{
 if(layer.hidden||over())return;
 if(e.key==='Escape'){e.preventDefault();e.stopImmediatePropagation();exit(true)}
 if(e.key==='Tab'){
  const btn=many('button:not(:disabled),summary',layer).filter(el=>el.checkVisibility());
  if(!layer.contains(document.activeElement)||(e.shiftKey?btn[0]:btn.at(-1))===document.activeElement){
   e.preventDefault();(e.shiftKey?btn.at(-1):btn[0]).focus()
  }
 }
},true);
const panel=$('.psheet');
let lastProof;
layer.addEventListener('pointerdown',e=>{lastProof=e.target.closest('.proof3')});
if(panel)new MutationObserver(()=>{
 if(!layer.hidden){
  $('.sheet3',layer).inert=!panel.hidden;
  if(panel.hidden)(lastProof?.isConnected?lastProof:$('[data-exit]',layer)).focus({preventScroll:true})
 }
}).observe(panel,{attributeFilter:['hidden']});
mountProgress({frames,openButton,label})
}
