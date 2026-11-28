// 同一份模拟考试，比较成绩总览内三种呈现。?variant=A / B / C
const byId = id => document.getElementById(id);
const icon = name => `<svg class="icon" aria-hidden="true"><use href="#${name}"></use></svg>`;
const variants = Object.keys(sceneNames);
const requested = new URLSearchParams(location.search).get('variant');
let variant = variants.includes(requested) ? requested : 'A';
let scope = '全部';
let selected = 'branch';
let current = null;
let personIndex = 0;
let rosterOpen = false;
let opener = null;
const dlg = byId('detail');
const shellNav = [
  ['考试与阅卷', [['考试配置','file-text'],['考试批改','circle-check'],['成绩中心','chart-column-increasing']]],
  ['题库与组卷', [['题库管理','book-open'],['组卷工作台','clipboard-list']]],
  ['学情与训练', [['学情总览','layout-dashboard'],['知识与训练','network']]],
];
byId('side').innerHTML = shellNav.map(([group,items]) =>
  `<div class="nav-group"><p>${group}</p>${items.map(([label,id]) =>
    `<span class="nav-link ${label==='成绩中心'?'active':''}">${icon(id)}${label}</span>`).join('')}</div>`).join('');
byId('rail').innerHTML = ['成绩总览','成绩明细','试题诊断','错因分析','课堂讲评','试卷评价'].map((s,i) =>
  `<span class="${i===0?'current':''}">${s}</span>`).join('');
document.querySelectorAll('[data-icon]').forEach(el => el.outerHTML = icon(el.dataset.icon));
function button(f, mode, label, style='small-link') {
  return `<button class="${style}" data-open="${f.id}" data-mode="${mode}">${label}</button>`;
}
function tag(f) {
  return `<div class="type">${icon(typeIcons[f.id])}${typeNames[f.id]}</div>`;
}
function miniPaper(f, interactive) {
  const p=f.people[0], work=workSamples(f.id,p)[0];
  const element = interactive ? 'button' : 'div';
  return `<${element} class="mini-paper" ${interactive?`data-open="${f.id}" aria-label="查看${p.name}的完整作答"`:''}>
    <span class="sample-by"><b>${p.name} · ${p.cls}</b><span>${work.q} · 作答节选</span></span>
    <span class="ink" style="display:block">${work.work.map(line=>`<span style="display:block">${line}</span>`).join('')}</span>
  </${element}>`;
}
function actions(f, primary=false) {
  const mainLabel = f.id === 'root' ? '对照两次作答' : `看${f.people[0].name}的作答`;
  return `<div class="actions">${button(f,'work',mainLabel+icon('chevron-right'),primary?'small-link primary-action':'small-link')}
    ${f.people.length>1?button(f,'list',`${f.people.length} 人名单`):''}</div>`;
}
function renderBrief(items) {
  const [f] = items;
  const both=f.people.filter(p=>p.both).length;
  const link=(f,mode,label)=>button(f,mode,label,'inline-action');
  const paras=[`第 16 题换了两次自变量，有 ${link(f,'list',`${f.people.length} 名学生`)} 至少一次选错分段表达式，${both} 人两问都错。讲评时可以先让学生圈出输入值所属的区间，再代入计算。${link(f,'work',`看${f.people[0].name}的两问作答`)}`];
  const root=items.find(i=>i.id==='root'), bright=items.find(i=>i.id==='bright');
  if(root) paras.push(`还有 ${link(root,'list',`${root.people.length} 名学生`)} 在本次第 12 题和上次第 9 题重复犯了同一个错：化简根式后，把根号内的数也加在了一起。${link(root,'work','对照两次作答')}`);
  if(bright) paras.push(`值得请一位学生讲讲第 21 题。${link(bright,'work','叶青禾')}用一个等式变形绕开了求根，拿到了这道题的满分。`);
  return `<article class="brief"><h3>${scope==='全部'?'两个班':scope}这次的作答里，先看分段函数</h3>${paras.map(t=>`<p>${t}</p>`).join('')}</article>`;
}
function renderSpecimen(items) {
  const f=items.find(f=>f.id===selected)??items[0];
  const people=items.map(item=>`<button data-select="${item.id}" aria-pressed="${item.id===f.id}">${item.people[0].name}<small>${item.short}</small></button>`).join('');
  return `<div class="specimen"><div class="seg-students" aria-label="代表作答">${people}</div><div class="compare">
    ${miniPaper(f,false)}<article class="${f.id}">${tag(f)}<h3 class="story-title">${f.title}</h3>
    <p class="summary">${f.summary}</p>${actions(f)}</article></div></div>`;
}
function render() {
  const items=scopedFindings(scope);
  byId('scope').innerHTML=['全部','1班','2班'].map(c=>`<button data-scope="${c}" aria-pressed="${scope===c}" class="${scope===c?'is-active':''}">${c}</button>`).join('');
  const classes=classRows.filter(c=>scope==='全部'||c.name===scope);
  byId('stats').innerHTML=classes.map(c=>scoreStats(c.name)).map(c=>`<tr><td>${c.name}</td><td>${c.count} 人</td><td>${c.avg}</td><td>${c.median}</td><td>${c.pass}</td><td>${c.high}</td></tr>`).join('');
  byId('range').textContent=`${scope==='全部'?'全部班级':scope} · ${classes.reduce((n,c)=>n+c.count,0)} 人参考`;
  byId('variant-name').textContent=`${variant} · ${sceneNames[variant]}`;
  byId('findings').innerHTML=({A:findingsForReview,B:renderBrief,C:renderSpecimen})[variant](items);
  renderStudentOverview(scope);
  renderRateTable(scope);
}
function cycle(dir) {
  variant=variants[(variants.indexOf(variant)+dir+variants.length)%variants.length];
  const next=new URL(location.href);next.searchParams.set('variant',variant);
  try { history.replaceState(null,'',next); } catch { location.search=next.search;return; }
  render();
}
function renderEvidence() {
  const f=current, p=f.people[personIndex];
  byId('detail-loc').textContent=({simplify:'试题诊断 · 失分作答',combine:'试题诊断 · 失分作答',branch:'试题诊断 · 本题作答',root:'错因分析 · 跨场反复',bright:'学生成绩 · 本题作答'})[f.id];
  byId('detail-title').textContent=f.short;
  const people=f.people.map((item,i)=>`<button data-person="${i}" aria-pressed="${i===personIndex}" class="${i===personIndex?'active':''}">${item.name} · ${item.cls}</button>`).join('');
  const navigation=f.people.length>1?`<div class="people-nav"><button data-toggle-list aria-expanded="${rosterOpen}">${rosterOpen?'收起':'展开'} ${f.people.length} 人名单</button>
    <div><button data-move="-1" ${personIndex===0?'disabled':''}>上一人</button><button data-move="1" ${personIndex===f.people.length-1?'disabled':''}>下一人</button></div></div>
    ${rosterOpen?`<div class="roster">${people}</div>`:''}`:'';
  const sheets=workSamples(f.id,p).map(w=>`<section class="sample-sheet"><h4>${w.q}</h4><p class="task">${w.task}</p><div class="paper-lines">${w.work.map(line=>`<div class="ink">${line}</div>`).join('')}</div><p class="note"><strong>作答观察</strong>${w.note}</p></section>`).join('');
  byId('detail-body').innerHTML=`${navigation}<div class="who"><strong>${p.name}</strong><small>${p.cls} · 模拟作答</small></div>
    <p class="context-note">${f.detail}</p>${sheets}`;
}
document.addEventListener('click',e=>{
  const b=e.target.closest('button');
  if(!b){if(e.target===dlg && e.clientX<dlg.getBoundingClientRect().left)dlg.close();return;}
  if(b.dataset.scope){scope=b.dataset.scope;selected='branch';render();byId('scope').querySelector('[aria-pressed=true]').focus();}
  else if(b.dataset.cycle)cycle(Number(b.dataset.cycle));
  else if(b.dataset.select){selected=b.dataset.select;render();byId('findings').querySelector('[aria-pressed=true]').focus();}
  else if(b.dataset.open){opener=b;current=[...scopedFindings(scope),...extraCauseEntries(scope)].find(f=>f.id===b.dataset.open);personIndex=0;rosterOpen=b.dataset.mode==='list';renderEvidence();byId('detail-body').scrollTop=0;dlg.showModal();}
  else if(b.id==='close')dlg.close();
  else if(b.hasAttribute('data-toggle-list')){rosterOpen=!rosterOpen;renderEvidence();dlg.querySelector('[data-toggle-list]').focus();}
  else if(b.hasAttribute('data-person')){personIndex=Number(b.dataset.person);renderEvidence();dlg.querySelector('[data-person].active').focus();}
  else if(b.dataset.move){personIndex+=Number(b.dataset.move);renderEvidence();(dlg.querySelector(`[data-move="${b.dataset.move}"]:not(:disabled)`)??dlg.querySelector('[data-move]:not(:disabled)')).focus();}
});
dlg.addEventListener('close',()=>opener?.focus({preventScroll:true}));
document.addEventListener('keydown',e=>{
  if(dlg.open||e.altKey||e.ctrlKey||e.metaKey||e.target.closest('input,textarea,select,summary,[contenteditable]'))return;
  if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();cycle(e.key==='ArrowLeft'?-1:1);}
});
