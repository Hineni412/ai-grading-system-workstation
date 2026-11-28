let rateOrder='rate';
const rateSorts={rate:'按得分率',number:'按题号',zero:'按 0 分占比',gap:'按班级差距'};
function renderStudentOverview(cls){
  const people=forClass(examStudents,cls);
  const ranks=people.map(p=>({...p,now:rankInClass(p,'total'),old:rankInClass(p,'prior')}));
  const ranking=(sign)=>ranks.filter(p=>(p.old-p.now)*sign>=5).sort((a,b)=>((b.old-b.now)-(a.old-a.now))*sign).slice(0,2)
    .map(p=>`<span>${p.name}<small>${p.cls} · ${p.old} → ${p.now} 名</small></span>`).join('')||'<span>本次无人</span>';
  byId('rank-summary').innerHTML=`<div><b>进步最多</b>${ranking(1)}</div><div><b>退步最多</b>${ranking(-1)}</div>`;
  const crossings=[[60,true,'新达及格'],[60,false,'跌破及格'],[85,true,'新进优秀'],[85,false,'跌出优秀']];
  byId('cross-summary').innerHTML=crossings.map(([line,up,label])=>{
    const n=people.filter(p=>up?p.prior<line&&p.total>=line:p.prior>=line&&p.total<line).length;
    return `<div><span>${label}</span><b>${n}<small> 人</small></b></div>`;
  }).join('');
}
function jumpRate(key){
  const table=byId('all-rates');
  table.open=true;
  const row=byId('rate-'+key);
  byId('rates-body').querySelector('.located')?.classList.remove('located');
  row.classList.add('located');row.scrollIntoView({block:'center'});row.focus({preventScroll:true});
}
function renderRateTable(cls){
  if(cls!=='全部'&&rateOrder==='gap')rateOrder='rate';
  byId('sort-rate').innerHTML=Object.entries(rateSorts).filter(([v])=>v!=='gap'||cls==='全部')
    .map(([v,label])=>`<option value="${v}" ${rateOrder===v?'selected':''}>${label}</option>`).join('');
  const rows=questionViews(cls);
  const sorter={rate:(a,b)=>a.rate-b.rate,number:(a,b)=>a.index-b.index,zero:(a,b)=>b.zeroShare-a.zeroShare,gap:(a,b)=>b.gap-a.gap};
  rows.sort((a,b)=>sorter[rateOrder](a,b)||a.index-b.index);
  byId('rate-count').textContent=`全卷 ${rows.length} 个评分项（含小问）`;
  byId('rate-head').innerHTML='<tr><th>题号</th><th>题型或内容</th><th>满分</th><th>得分率</th><th>满分 / 部分 / 0 分人数</th><th>0 分占比</th>'+(cls==='全部'?'<th>1 班 / 2 班得分率</th>':'')+'</tr>';
  byId('rates-body').innerHTML=rows.map(q=>`<tr id="rate-${q.key}" tabindex="-1">
    <th scope="row">${q.label}</th><td>${q.topic}</td><td>${q.max}</td><td><b>${percent(q.rate)}</b></td>
    <td>${q.full} / ${q.partial} / ${q.zero}</td><td>${percent(q.zeroShare)}</td>${cls==='全部'?`<td>${q.perClass.map(percent).join(' / ')}</td>`:''}</tr>`).join('');
}
function findingsForReview(items){
  const rows=questionViews(scope),people=forClass(examStudents,scope);
  const causes=extraCauseEntries(scope).sort((a,b)=>b.people.length-a.people.length);
  const branch=items.find(f=>f.id==='branch'), root=items.find(f=>f.id==='root'), bright=items.find(f=>f.id==='bright');
  const high=rows.toSorted((a,b)=>b.lost-a.lost||a.index-b.index).slice(0,2);
  function jump(q){return `<button class="small-link" data-rate="${q.key}">表中看这题 ${icon('chevron-right')}</button>`;}
  function lead(q){
    const total=`${q.lost} / ${people.length} 人未满分 · 得分率 ${percent(q.rate)}`;
    const heading=`<div class="q-title"><h3>${q.label} · ${q.topic}</h3><span>${total}</span></div>`;
    if(q.key==='12'){
      return `<article class="q-finding evidence"><div>${heading}<div class="cause-lines">${causes.map(f=>`<div><b>${f.people.length} 人</b><span>${f.short}</span>${button(f,'work','看作答')}</div>`).join('')}</div>
      <div class="q-foot">${root?button(root,'list',`其中 ${root.people.length} 人上次也错在合并 · 看名单`):''}${jump(q)}</div></div>${miniPaper(causes[0],true)}</article>`;
    }
    return `<article class="q-finding">${heading}<p class="summary">尚无已归类的具体错因。${q.zero} 人得 0 分，${q.partial} 人有部分得分。</p>
      <div class="q-foot">${q.key==='21'&&bright?button(bright,'work','看叶青禾的满分解法'):''}${jump(q)}</div></article>`;
  }
  const both=branch.people.filter(p=>p.both).length;
  return `<div class="q-intro"><b>失分人数最多的两题</b><span>每题按未满分学生计数</span></div>${high.map(lead).join('')}
    <div class="across"><div>${tag(branch)}<h3>第 16 题 · 两问都选错函数表达式</h3><p>${branch.people.length} 人至少一问选错，其中 ${both} 人两问都选错。</p></div>
    <div>${button(branch,'work','看两问作答')}${button(branch,'list',`${branch.people.length} 人名单`)}</div></div>`;
}
byId('sort-rate').addEventListener('change',e=>{rateOrder=e.target.value;renderRateTable(scope);});
document.addEventListener('click',e=>{const b=e.target.closest('[data-rate]');if(b)jumpRate(b.dataset.rate);});
