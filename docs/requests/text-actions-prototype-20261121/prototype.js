const byId=id=>document.getElementById(id);
const query=new URLSearchParams(location.search || location.hash.split('?')[1] || '');
let design=Object.hasOwn(designs,query.get('variant'))?query.get('variant'):'A';
let scene=Object.hasOwn(scenes,query.get('scene'))?query.get('scene'):'card';
const reader=byId('reader');
let dialogState=null;
function setPressed(selector,attribute,value){
  document.querySelectorAll(selector).forEach(el=>el.setAttribute('aria-pressed',String(el.dataset[attribute]===value)));
}
function draw(side,focusKey){
  const shape=side==='before'?'old':design;
  byId(side).innerHTML=scene==='card'?card(side,shape):scene==='list'?draftList(side,shape):mistakeList(side,shape);
  if(focusKey)byId(side).querySelector('[data-act="'+focusKey+'"]')?.focus({preventScroll:true});
}
function showExamples(writeUrl){
  byId('before-title').textContent=scenes[scene].before;
  byId('after-title').textContent=designs[design].title;
  byId('variant-tag').textContent=designs[design].tag;
  byId('scene-position').textContent=scenes[scene].place;
  byId('scope-note').textContent=scenes[scene].note;
  byId('verdict-title').textContent=design==='A'?'正式界面已采用 A':design==='B'?'辨认最直接':'列表更紧凑';
  byId('verdict').textContent=designs[design].reason;
  setPressed('[data-design]','design',design);setPressed('[data-scene]','scene',scene);
  draw('before');draw('after');
  if(writeUrl){
    const url=new URL(location.href);
    url.searchParams.set('variant',design);url.searchParams.set('scene',scene);url.hash='compare';
    try{history.replaceState(null,'',url)}catch{location.hash='compare?'+url.searchParams}
  }
}
function changeDesign(value){
  if(value===design)return;
  design=value;sides.after.menu='';showExamples(true);
}
function stepDesign(delta){
  const keys=Object.keys(designs);
  changeDesign(keys[(keys.indexOf(design)+delta+keys.length)%keys.length]);
}
function showPage(){
  const list=location.hash.split('?')[0]==='#inventory';
  byId('inventory').hidden=!list;byId('compare').hidden=list;
  byId(list?'nav-inventory':'nav-compare').setAttribute('aria-current','page');
  byId(list?'nav-compare':'nav-inventory').removeAttribute('aria-current');
}
function dialogContent(part){
  const q=questions[dialogState.q];
  byId('dialog-content').innerHTML='<div class="reader-tabs" role="group" aria-label="阅读内容"><button data-part="answer" aria-pressed="'+(part==='answer')+'">答案与解析</button><button data-part="stem" aria-pressed="'+(part==='stem')+'">完整题面</button></div>'+
    (part==='answer'?'<h3>参考答案</h3><p>'+q.answer+'</p><h3>解析</h3><p class="answer-proof">'+q.proof+'</p>':'<h3>完整题面</h3><p>'+q.text+'</p>');
}
function openReader(side,action,q){
  dialogState={side,action,q};
  byId('dialog-source').textContent=side==='before'?scenes[scene].before:designs[design].title;
  byId('dialog-title').textContent=action==='answer'?'第 8 题 · 答案与解析':'第 '+(Number(action.split(':')[1])+1)+' 题 · 推荐题预览';
  dialogContent(action==='answer'?'answer':'stem');reader.showModal();
}
function editMistake(side,action,i){
  dialogState={side,action,i};
  byId('dialog-source').textContent='典型错法';
  byId('dialog-title').textContent='调整错法名称';
  byId('dialog-content').innerHTML='<form id="demo-edit"><label>错法名称<input id="edit-name" required maxlength="50"></label><div class="edit-actions"><button class="demo-btn" type="submit">保存</button><button class="demo-btn" type="button" id="cancel-edit">取消</button></div></form>';
  byId('edit-name').value=sides[side].mistakes[i].name;
  byId('demo-edit').onsubmit=e=>{e.preventDefault();const name=byId('edit-name').value.trim();if(!name)return;sides[side].mistakes[i].name=name;draw(side);reader.close()};
  byId('cancel-edit').onclick=()=>reader.close();
  reader.showModal();byId('edit-name').focus();
}
function operate(side,action){
  const [verb,key]=action.split(':'),i=Number(key),s=sides[side];
  if(verb==='answer'||verb==='preview'){openReader(side,action,verb==='answer'?0:s.drafts[i].q);return}
  if(verb==='edit'){editMistake(side,action,i);return}
  let focus=action;
  switch(verb){
    case 'fold':s.expanded=!s.expanded;break;
    case 'menu':s.menu=s.menu===key?'':key;break;
    case 'lock':s.drafts[i].locked=!s.drafts[i].locked;break;
    case 'replace':s.drafts[i].q=(s.drafts[i].q+1)%questions.length;break;
    case 'exclude':s.drafts[i].removed=true;s.menu='';focus='restore:'+key;break;
    case 'restore':s.drafts[i].removed=false;focus='preview:'+key;break;
    case 'reject':s.mistakes[i].removed=true;s.menu='';focus='undo:'+key;break;
    case 'undo':s.mistakes[i].removed=false;focus=side==='after'&&design==='C'?'menu:mistake-'+key:'edit:'+key;break;
    default:return;
  }
  draw(side,focus);
}
for(const side of ['before','after'])byId(side).addEventListener('click',e=>{
  const btn=e.target.closest('button[data-act]');if(btn&&!btn.disabled)operate(side,btn.dataset.act);
});
byId('dialog-content').addEventListener('click',e=>{
  const btn=e.target.closest('[data-part]');if(!btn)return;
  dialogContent(btn.dataset.part);byId('dialog-content').querySelector('[data-part="'+btn.dataset.part+'"]').focus();
});
byId('close-dialog').onclick=()=>reader.close();
reader.addEventListener('close',()=>{
  if(dialogState)byId(dialogState.side).querySelector('[data-act="'+dialogState.action+'"]')?.focus({preventScroll:true});
  dialogState=null;
});
document.querySelectorAll('[data-design]').forEach(btn=>btn.onclick=()=>changeDesign(btn.dataset.design));
document.querySelectorAll('[data-scene]').forEach(btn=>btn.onclick=()=>{
  scene=btn.dataset.scene;sides.before.menu='';sides.after.menu='';showExamples(true);
});
byId('prev-design').onclick=()=>stepDesign(-1);byId('next-design').onclick=()=>stepDesign(1);
document.addEventListener('keydown',e=>{
  if(reader.open||byId('compare').hidden||e.target.closest('input,textarea,select,[contenteditable=true]')||e.ctrlKey||e.altKey||e.metaKey)return;
  if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();stepDesign(e.key==='ArrowLeft'?-1:1)}
  if(e.key==='Escape')for(const side of ['before','after']){
    const key=sides[side].menu;if(key){sides[side].menu='';draw(side,'menu:'+key)}
  }
});
window.addEventListener('hashchange',showPage);
initInventory();showExamples(false);showPage();
