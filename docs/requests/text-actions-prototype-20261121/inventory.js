const moduleNames={workbench:'工作台与通用控件',exam:'考试配置、批改与复核',bank:'题库',assembly:'组卷',results:'成绩中心',training:'学情与训练',settings:'设置与名单'};
const kindNames={G:'共用弱化按钮',N:'提示条文字操作',A:'答案弹窗 · 默认灰字',O:'答案弹窗 · 已有描边',M:'手写文字或标题行',L:'采用按钮样式的链接',P:'普通链接或导航',X:'其他原生按钮',S:'原生折叠区',I:'图标按钮',Y:'仅有箭头的弱化按钮',H:'说明问号',Z:'已有描边或展示示例',F:'共用定义'};
const decisions={
  fold:['原位展开','用常显箭头表达开合；独立入口可加淡底。','fold-action','down'],
  read:['打开阅读窗口','给独立阅读入口加细框和图标。','outline-action','book'],
  inline:['行内操作','给动作文字加细下划线，让相邻说明保持正常字形。','text-action',''],
  danger:['移除或终止','保留具体动词；行内危险动作使用红色下划线。','text-action danger-action',''],
  sort:['表头排序','表头常显排序符号，当前方向与列名放在一起。','fold-action',''],
  tools:['工具栏操作','给成组工具保留固定位置和简短、可读的名称。','outline-action',''],
  command:['执行操作','对需要明确执行的命令使用小号描边按钮。','outline-action',''],
  link:['打开或定位','常显主题色与细下划线，标明可进入的对象。','text-action',''],
  paid:['可能收费的操作','使用描边按钮，保留费用提示与原确认步骤。','outline-action',''],
  icon:['图标操作','保留图标与可读名称，键盘焦点有清楚的轮廓。','outline-action',''],
  source:['实现位置','计数以业务页面的调用为准。','',''],
  ref:['对照位置','沿用这里的专用控件；本次不作统一替换。','','']
};
const auditRows=[];
for(const [area,groups] of Object.entries(window.buttonAudit)){
  for(const [file,place,entries] of groups)for(const [line,column,kind,decision,label,note='',hidden=0] of entries){
    auditRows.push({area,file,place,line,column,kind,decision,label,note,hidden,number:auditRows.length});
  }
}
const mainRow=r=>['G','N','A'].includes(r.kind);
const handRow=r=>['M','L'].includes(r.kind);
const sets={targets:r=>mainRow(r)||handRow(r),main:mainRow,hand:handRow,answer:r=>['A','O'].includes(r.kind),hidden:r=>r.hidden,
  relative:r=>!mainRow(r)&&!handRow(r)&&!['X','P'].includes(r.kind),links:r=>['L','P'].includes(r.kind),other:r=>r.kind==='X',all:()=>true};
const pageSize=24;
let auditPage=1;
function shortSource(r){return r.file.split('/').at(-1)+' · 第 '+r.line+' 行'}
function suggestion(r){
  if(r.hidden&&r.kind==='G'){
    const d=decisions[r.decision];
    return [d[0],'在错法行中常显「'+r.label+'」，鼠标移入后再加强反馈。',d[2],d[3]];
  }
  if(r.hidden&&r.file.endsWith('StudentPicker.vue'))return ['常显概况图标','在每个学生名字旁保留概况图标，悬停或聚焦时显示全名。','outline-action','info'];
  if(r.hidden)return ['常显行操作','行内保留可见的操作或「更多操作」入口。','menu-trigger','more'];
  if(r.kind==='O')return ['沿用现有描边','与其他答案入口使用相同的书本图标和按钮文字。','outline-action','book'];
  if(r.kind==='S')return ['保留原生开合','保留现有折叠语义，让标记能表示当前方向。','fold-action','down'];
  return decisions[r.decision];
}
function auditPreview(r){
  const rec=suggestion(r);
  const dlg=document.getElementById('reader');
  document.getElementById('dialog-source').textContent=moduleNames[r.area]+' › '+r.place;
  document.getElementById('dialog-title').textContent=r.label;
  const oldShape=r.kind==='O'?'outline-action':handRow(r)?'custom-sample':'ghost';
  const sourceText=r.hidden?'移开鼠标时，这个操作被隐藏。':handRow(r)?'手写入口在原页使用自己的字号、颜色和间距。':'按当前控件的默认状态示意。';
  const label=safeText(r.label), example=rec[2]||'outline-action';
  const old=r.hidden?'<span class="sample-absence">此处没有可见按钮</span>':'<span class="sample '+oldShape+'">'+label+'</span>';
  const proposedLabel=rec[3]==='more'?'更多操作':rec[3]==='info'?'':r.kind==='A'||r.kind==='O'?(r.label==='答案与解析'?'查看答案与解析':label):label;
  document.getElementById('dialog-content').innerHTML='<div class="sample-pair"><section><h3>当前外观示意</h3>'+old+'<p>'+sourceText+'</p></section>'+
    '<section><h3>建议外观示意</h3><span class="sample '+example+'">'+(rec[3]?icon(rec[3]):'')+'<span class="btn-text">'+proposedLabel+(r.decision==='sort'?' ↕':'')+'</span></span><p>'+rec[1]+'</p></section></div>'+
    '<p class="small-note">这里对照静置样式。三个可实际操作的场景在「交互对照」中。</p>';
  dlg.showModal();
}
function initInventory(){
  const id=s=>document.getElementById(s), search=id('search'), area=id('module-filter'), kind=id('kind-filter');
  for(const [k,n] of Object.entries(moduleNames))area.add(new Option(n,k));
  const scores=[['main','共用弱化文字'],['hand','相似的手写入口'],['answer','答案弹窗入口'],['hidden','整项悬停出现']];
  const count=k=>auditRows.filter(sets[k]).length;
  id('scope-count').textContent=count('targets');
  id('summary-counts').innerHTML=scores.map(([k,label])=>'<button data-scope="'+k+'"><strong>'+count(k)+'</strong>'+label+'</button>').join('');
  id('method').innerHTML='<p>2026 年 11 月 21 日的工作区快照。312 处共用文字入口分布在 92 个 Vue 文件中，由 270 处直接使用、18 处默认答案弹窗、24 处提示条操作组成。按模板的具体调用逐处编号，条件分支分别计数。同一模板被多个页面或多行数据复用时计一次。</p>'+
    '<p>使用 Vue 模板解析器读取 frontend/src 的正式组件与视图，追踪路由引用、按钮变体和组件默认值。所列 19 个答案入口中，题卡摘要 1 处已描边。静置时整项消失的 12 处与其他清单有交集。鼠标悬停只改变底色时，按钮文字仍可见。</p>'+
    '<p>另外核对了 363 个原生按钮、86 个原生折叠标题和 36 个链接。结合页面样式列出 85 个单独实现的相似按钮，以及 2 个沿用文字按钮样式的链接。其他原生按钮、导航链接、图标、说明问号、原生折叠和展示样例均可切换查看。旧组件没有接入当前入口时标在源码位置下。测试、历史原型、导出报告和第三方组件内部的元素不计入业务入口。</p>';
  function display(){
    const q=search.value.trim().toLowerCase();
    const rows=auditRows.filter(r=>sets[kind.value](r)&&(!area.value||r.area===area.value)&&(!q||
      [moduleNames[r.area],r.place,r.file,r.label,r.note,kindNames[r.kind],r.kind==='A'||r.kind==='O'?'答案与解析 QuestionAnswerPreview':''].join(' ').toLowerCase().includes(q)));
    const pages=Math.max(1,Math.ceil(rows.length/pageSize));
    auditPage=Math.max(1,Math.min(auditPage,pages));
    const offset=(auditPage-1)*pageSize, slice=rows.slice(offset,offset+pageSize);
    id('matched').textContent=rows.length+' 个位置 · '+new Set(rows.map(r=>r.file)).size+' 个文件';
    id('page-num').textContent=rows.length?'第 '+auditPage+' / '+pages+' 页 · 显示 '+(offset+1)+'–'+(offset+slice.length)+' 处':'0 个位置';
    id('prev-page').disabled=auditPage<=1;id('next-page').disabled=auditPage>=pages;
    id('empty').hidden=!!rows.length;
    id('items').innerHTML=slice.map(r=>{
      const d=suggestion(r), path='frontend/src/'+r.file, loc=path+':'+r.line+':'+r.column;
      const src='<details><summary>'+safeText(shortSource(r))+'</summary><a href="../../../'+path+'" target="_blank" rel="noopener"><code>'+safeText(loc)+'</code></a></details>';
      const btn=['X','P','S','I','H','Z','Y','F'].includes(r.kind)&&!r.hidden?'':' <button type="button" class="look" data-audit="'+r.number+'" aria-haspopup="dialog" aria-label="查看'+safeText(r.label)+'的样式对照">看样式</button>';
      return '<tr><td><span class="where">'+safeText(r.place)+'</span><small>'+moduleNames[r.area]+'</small>'+src+'</td><td>'+safeText(r.label)+(r.note?'<small>'+safeText(r.note)+'</small>':'')+'</td><td>'+kindNames[r.kind]+'</td><td>'+d[0]+btn+'</td></tr>';
    }).join('');
    document.querySelectorAll('[data-scope]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.scope===kind.value)));
  }
  function resetPage(){auditPage=1;display()}
  for(const el of [kind,area])el.addEventListener('change',resetPage);
  search.addEventListener('input',resetPage);
  id('summary-counts').addEventListener('click',e=>{const b=e.target.closest('[data-scope]');if(b){kind.value=b.dataset.scope;area.value='';search.value='';resetPage()}});
  id('prev-page').onclick=()=>{auditPage--;display();id('matched').scrollIntoView({block:'start'})};
  id('next-page').onclick=()=>{auditPage++;display();id('matched').scrollIntoView({block:'start'})};
  id('items').addEventListener('click',e=>{const b=e.target.closest('[data-audit]');if(b)auditPreview(auditRows[Number(b.dataset.audit)])});
  display();
}
