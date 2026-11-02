(function(){
  const params=new URLSearchParams(location.search),hasStudent=KG.students.some(s=>s.id===params.get('student'));
  const state={student:hasStudent?params.get('student'):'lin',node:KG.chainNode(params.get('node'))?params.get('node'):'e4',
    edge:KG.chainLink(params.get('edge'))?params.get('edge'):'',focus:KG.chainStage(params.get('focus'))?params.get('focus'):'all',
    kind:'all',neighbors:false,weakOnly:false,tab:'graph',open:params.get('view')!=='list',evidenceNode:'',overlay:null,candidates:false,trainNode:''};
  const body=document.getElementById('personalBody'),overlay=document.getElementById('overlayRoot'),personal=document.getElementById('personal');
  let returnFocus=null;
  const profile=student=>KG.chainProfile(student);
  const count=nodes=>({weak:nodes.filter(n=>n.tier==='weak').length,unsteady:nodes.filter(n=>n.tier==='unsteady').length,insufficient:nodes.filter(n=>n.tier==='insufficient').length,observed:nodes.filter(n=>n.rows.length).length});
  function syncUrl(){
    const url=new URL(location.href);url.searchParams.set('variant','A');url.searchParams.set('student',state.student);url.searchParams.set('node',state.node);url.searchParams.set('focus',state.focus);url.searchParams.delete('chapter');
    if(state.edge)url.searchParams.set('edge',state.edge);else url.searchParams.delete('edge');
    if(!state.open)url.searchParams.set('view','list');else url.searchParams.delete('view');
    history.replaceState(null,'',url);
  }
  function renderRoster(){
    const query=document.getElementById('studentSearch').value.trim();
    document.getElementById('rosterBody').innerHTML=KG.students.filter(s=>`${s.name}${s.code}${s.className}`.includes(query)).map(s=>{
      const c=count(profile(s.id));
      return `<tr><td><button class="student-name" data-action="student" data-student="${s.id}">${s.name}</button><br><span class="muted small">${s.code}</span></td><td>${s.className}</td><td>${s.recent}</td><td><span class="${c.weak?'tier-weak':'muted'}">${c.weak} 项</span></td><td>${c.insufficient} 项</td><td><button class="text-button" data-action="student" data-student="${s.id}">查看个人详情 ${KG.icon('chevron-right',14)}</button></td></tr>`;
    }).join('')||'<tr><td colspan="6" class="muted">没有匹配的示例学生。</td></tr>';
  }
  function render(){
    state.nodes=profile(state.student);
    const student=KG.students.find(s=>s.id===state.student),c=count(state.nodes);
    personal.hidden=!state.open;document.body.dataset.personalOpen=String(state.open);document.getElementById('rosterPage').inert=state.open;
    document.getElementById('personalTitle').textContent=student.name;document.getElementById('studentAvatar').textContent=student.name[0];document.getElementById('studentMeta').textContent=`${student.className} · ${student.code}`;
    document.getElementById('studentSummary').innerHTML=c.observed?`<button class="summary-weak" data-action="weak-list" title="查看薄弱与待观察节点">主线薄弱 ${c.weak} 项</button> · 还不稳 ${c.unsteady} 项 · ${c.observed}/15 个节点有示例证据`:'主线暂无独立作答，所有节点保持待测';
    document.getElementById('studentPicker').value=state.student;
    document.getElementById('graphTab').setAttribute('aria-selected',String(state.tab==='graph'));document.getElementById('evidenceTab').setAttribute('aria-selected',String(state.tab==='evidence'));
    body.innerHTML=state.tab==='graph'?KG.chainRender(state):KG.chainAllEvidence(state);syncUrl();
  }
  function modalState(active){personal.inert=active;document.querySelector('.chain-demo').inert=active;}
  function renderOverlay(focus=true){
    const scroll=overlay.querySelector('.sheet-content')?.scrollTop||0;
    if(!state.overlay){overlay.innerHTML='';modalState(false);return;}
    overlay.innerHTML=state.overlay.type==='training'?KG.chainTrainingSheet(state):state.overlay.type==='evidence'?KG.chainEvidenceSheet(state):KG.chainListSheet(state,state.overlay.type==='weak');
    modalState(true);
    if(focus)overlay.querySelector('.sheet .icon-button')?.focus();
    else{overlay.querySelector('.sheet-content').scrollTop=scroll;overlay.querySelector('[data-action=candidates]')?.focus({preventScroll:true});}
  }
  function closeOverlay(restore=true){state.overlay=null;state.candidates=false;renderOverlay();if(restore){if(returnFocus?.isConnected)returnFocus.focus({preventScroll:true});else body.querySelector(`.chain-node[data-node="${state.node}"]`)?.focus({preventScroll:true});}}
  function openOverlay(value,target){returnFocus=target;state.overlay=value;renderOverlay();}
  function focusDetail(){if(innerWidth<=900)body.querySelector('.chain-inspector')?.scrollIntoView({block:'start'});}
  function chooseNode(id){
    if(!KG.chainNode(id))return;state.node=id;state.edge='';state.tab='graph';state.open=true;
    if(state.focus!=='all'&&KG.chainNode(id).stage!==state.focus)state.focus='all';render();
    body.querySelector(`.chain-node[data-node="${id}"]`)?.focus({preventScroll:true});focusDetail();
  }
  function chooseEdge(id){
    const edge=KG.chainLink(id);if(!edge)return;state.edge=id;state.node=edge.to;state.tab='graph';state.open=true;
    if(state.kind!=='all'&&state.kind!==edge.kind)state.kind=edge.kind;
    if(state.focus!=='all'&&KG.chainNode(edge.from).stage!==state.focus&&KG.chainNode(edge.to).stage!==state.focus)state.focus='all';render();
    body.querySelector(`.chain-edge[data-edge="${id}"]`)?.focus({preventScroll:true});focusDetail();
  }
  function closePersonal(){state.open=false;render();document.querySelector(`.student-name[data-student="${state.student}"]`)?.focus();}
  document.addEventListener('click',event=>{
    const target=event.target.closest('[data-action]');if(!target||target.disabled)return;
    switch(target.dataset.action){
      case 'student':state.student=target.dataset.student;state.open=true;state.tab='graph';state.evidenceNode='';render();document.getElementById('graphTab').focus();break;
      case 'close-personal':closePersonal();break;
      case 'node':chooseNode(target.dataset.node);break;
      case 'edge':chooseEdge(target.dataset.edge);break;
      case 'focus':{
        state.focus=target.dataset.focus;state.neighbors=false;state.edge='';state.tab='graph';
        if(state.focus!=='all'){const rows=state.nodes.filter(n=>n.stage===state.focus);state.node=(rows.find(n=>n.tier==='weak')||rows[0]).id;}
        render();body.querySelector(`[data-action=focus][data-focus="${state.focus}"]`)?.focus({preventScroll:true});break;
      }
      case 'kind':state.kind=target.dataset.kind;if(state.edge&&state.kind!=='all'&&KG.chainLink(state.edge).kind!==state.kind)state.edge='';render();body.querySelector(`[data-action=kind][data-kind="${state.kind}"]`)?.focus({preventScroll:true});break;
      case 'tab':state.tab=target.dataset.tab;state.evidenceNode='';render();document.getElementById(state.tab==='graph'?'graphTab':'evidenceTab').focus();break;
      case 'node-evidence':state.evidenceNode=target.dataset.node||state.node;state.tab='evidence';render();document.getElementById('evidenceTab').focus();break;
      case 'all-evidence':state.evidenceNode='';render();break;
      case 'map-top':body.scrollTo({top:0});break;
      case 'evidence':openOverlay({type:'evidence',node:target.dataset.node,row:Number(target.dataset.row)},target);break;
      case 'train':state.trainNode=target.dataset.node||state.node;state.candidates=false;openOverlay({type:'training'},target);break;
      case 'candidates':state.candidates=!state.candidates;renderOverlay(false);break;
      case 'close-overlay':closeOverlay();break;
      case 'weak-list':openOverlay({type:'weak'},target);break;
      case 'link-list':openOverlay({type:'links'},target);break;
      case 'overlay-node':closeOverlay(false);chooseNode(target.dataset.node);break;
      case 'overlay-edge':closeOverlay(false);chooseEdge(target.dataset.edge);break;
    }
  });
  document.addEventListener('change',event=>{
    if(event.target.id==='studentPicker'){state.student=event.target.value;renderRoster();render();}
    if(event.target.id==='directNeighbors'){state.neighbors=event.target.checked;render();document.getElementById('directNeighbors')?.focus({preventScroll:true});}
    if(event.target.id==='weakOnly'){state.weakOnly=event.target.checked;render();document.getElementById('weakOnly')?.focus({preventScroll:true});}
  });
  document.getElementById('studentSearch').addEventListener('input',renderRoster);
  document.addEventListener('keydown',event=>{
    if(event.key==='Escape'){
      if(state.overlay){event.preventDefault();closeOverlay();}
      else if(state.edge){event.preventDefault();state.edge='';render();body.querySelector(`.chain-node[data-node="${state.node}"]`)?.focus({preventScroll:true});}
      else if(state.open){event.preventDefault();closePersonal();}return;
    }
    if(state.overlay){
      if(event.key==='Tab'){
        const items=[...overlay.querySelectorAll('button:not(:disabled),a[href],input,select,summary,[tabindex="0"]')],first=items[0],last=items.at(-1);
        if(event.shiftKey&&document.activeElement===first){event.preventDefault();last?.focus();}else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus();}
      }return;
    }
    if(event.target.closest('input,select,textarea,[contenteditable=true]'))return;
    if(event.target.matches('[role=button]')&&['Enter',' '].includes(event.key)){event.preventDefault();event.target.dispatchEvent(new MouseEvent('click',{bubbles:true}));return;}
    if(event.target.matches('.chain-node')&&['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key)){
      const i=KG.chainNodes.findIndex(n=>n.id===event.target.dataset.node),row=i%5,col=Math.floor(i/5);
      const nextCol=Math.max(0,Math.min(2,col+(event.key==='ArrowLeft'?-1:event.key==='ArrowRight'?1:0))),nextRow=Math.max(0,Math.min(4,row+(event.key==='ArrowUp'?-1:event.key==='ArrowDown'?1:0)));
      event.preventDefault();chooseNode(KG.chainNodes[nextCol*5+nextRow].id);
    }
  });
  document.getElementById('studentPicker').innerHTML=KG.students.map(s=>`<option value="${s.id}">${s.name} · ${s.className}</option>`).join('');
  KG.icons(document);renderRoster();render();
})();
