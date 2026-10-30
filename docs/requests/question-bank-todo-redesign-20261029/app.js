import {createData} from './data.js?rev=2';
import {header,bankView,resultsView} from './render.js?rev=2';
import {dialogMarkup} from './dialogs.js?rev=2';
const query=new URLSearchParams(location.search);
const initial=['mixed','empty','ai','pool','error'].includes(query.get('scenario'))?query.get('scenario'):'mixed';
const main=document.querySelector('main'),dialog=document.querySelector('#dialog');
let opener=null,toastTimer,activeDialog=null;
let s={scenario:initial,surface:query.get('surface')==='results'?'results':'bank',data:createData(initial),mode:'manual',filter:'all',selected:null,maintenance:false,result:'',poolProposed:false,reportDone:false,aiStep:'analysis',reportStep:'causes'};
function startingMode(){s.mode=s.data.manual.length?'manual':s.data.ai.length?'ai':s.data.pool.length?'pool':'manual';}
startingMode();
if(['manual','ai','pool'].includes(query.get('mode')))s.mode=query.get('mode');
function rows(){return s.mode==='pool'?s.data.pool:s.data.manual.filter(q=>s.filter==='all'||q.kind===s.filter);}
function render(){
 const available=rows();if(!available.some(q=>q.id===s.selected))s.selected=available[0]?.id??null;
 const scroll=main.scrollTop;
 document.querySelector('#page-header').innerHTML=header(s);
 main.innerHTML=s.surface==='bank'?bankView(s):resultsView();
 main.scrollTop=scroll;
 document.querySelector('#basket').hidden=s.surface!=='bank';
 document.querySelectorAll('.sidebar [data-surface]').forEach(b=>{b.classList.toggle('active',b.dataset.surface===s.surface);b.setAttribute('aria-current',b.dataset.surface===s.surface?'page':'false');});
 document.querySelector('#scenario').value=s.scenario;
 document.querySelector('[data-action="compare"]').textContent=s.surface==='bank'?'对照成绩中心入口':'返回题库待处理';
 const url=new URL(location.href);url.searchParams.set('scenario',s.scenario);url.searchParams.set('surface',s.surface);url.searchParams.set('mode',s.mode);history.replaceState(null,'',url);
}
function toast(message){const box=document.querySelector('#toast');clearTimeout(toastTimer);box.textContent=message;box.hidden=false;toastTimer=setTimeout(()=>{box.hidden=true;},3200);}
function openModal(type,q){activeDialog=type;if(!dialog.open)opener=document.activeElement;document.querySelector('#dialog-content').innerHTML=dialogMarkup(s,type,q);if(!dialog.open)dialog.showModal();dialog.querySelector('button')?.focus();}
function closeModal(){dialog.close();}
dialog.addEventListener('close',()=>{if(opener?.isConnected)opener.focus();else document.querySelector('.qrow.active')?.focus({preventScroll:true});});
dialog.addEventListener('click',event=>{if(event.target===dialog){const r=dialog.getBoundingClientRect();if(event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom)closeModal();}});
function findQuestion(id){return [...s.data.manual,...s.data.pool].find(q=>q.id===Number(id));}
function reset(scenario=s.scenario){clearTimeout(toastTimer);document.querySelector('#toast').hidden=true;s.scenario=scenario;s.data=createData(scenario);s.filter='all';s.selected=null;s.result='';s.maintenance=false;s.poolProposed=false;s.reportDone=false;s.aiStep='analysis';s.reportStep='causes';s.surface='bank';startingMode();render();main.scrollTop=0;}
function complete(id,message){const before=rows();const index=before.findIndex(q=>q.id===Number(id));s.data.manual=s.data.manual.filter(q=>q.id!==Number(id));s.data.pool=s.data.pool.filter(q=>q.id!==Number(id));const after=rows();s.selected=after[Math.min(Math.max(index,0),after.length-1)]?.id??null;closeModal();render();toast(message);document.querySelector('.qrow.active')?.focus({preventScroll:true});}
document.addEventListener('toggle',event=>{if(event.target.matches?.('.maintenance'))s.maintenance=event.target.open;},true);
document.addEventListener('change',event=>{
 if(event.target.id==='scenario')reset(event.target.value);
 if(event.target.id==='publish-check')dialog.querySelector('[data-action="publish-pool"]').disabled=!event.target.checked;
});
document.addEventListener('click',event=>{
 const b=event.target.closest('button');if(!b||b.disabled)return;
 if(b.dataset.aiStep||b.dataset.reportStep){
   const isRepair=!!b.dataset.aiStep,key=isRepair?b.dataset.aiStep:b.dataset.reportStep;
   if(isRepair)s.aiStep=key;else s.reportStep=key;
   const selector='[data-'+(isRepair?'ai':'report')+'-step="'+key+'"]';
   if(dialog.open&&activeDialog==='ai'){document.querySelector('#dialog-content').innerHTML=dialogMarkup(s,'ai');dialog.querySelector(selector)?.focus({preventScroll:true});}
   else{render();main.querySelector(selector)?.focus({preventScroll:true});}
   return;
 }

 if(b.dataset.mode){s.mode=b.dataset.mode;s.filter='all';s.selected=null;render();document.querySelector('[data-mode="'+s.mode+'"]')?.focus({preventScroll:true});return;}
 if(b.dataset.filter){s.filter=b.dataset.filter;s.selected=null;render();document.querySelector('[data-filter="'+s.filter+'"]')?.focus({preventScroll:true});return;}
 if(b.dataset.q){s.selected=Number(b.dataset.q);render();document.querySelector('[data-q="'+s.selected+'"]')?.focus({preventScroll:true});return;}
 if(b.dataset.surface){s.surface=b.dataset.surface;render();main.scrollTop=0;return;}
 if(b.dataset.demo){openModal('demo');return;}
 switch(b.dataset.action){
 case 'ai':openModal('ai');break;
 case 'close':closeModal();break;
 case 'compare':s.surface=s.surface==='bank'?'results':'bank';render();main.scrollTop=0;break;
 case 'reset':reset();toast('演示已重置。所有操作均未写入真实数据。');break;
 case 'retry':reset('mixed');toast('已读取合成演示清单。');break;
 case 'confirm-question':complete(b.dataset.id,'演示已确认，已打开下一题。');break;
 case 'edit':openModal('edit',findQuestion(b.dataset.id));break;
 case 'save-edit':{
   const value=document.querySelector('#edit-text').value.trim();if(!value){toast('请先填写要保存的内容。');break;}
   const q=findQuestion(b.dataset.id);if(q.kind==='source')q.stem=value;else q.points=value.split(String.fromCharCode(10)).filter(Boolean);
   q.typeLabel=document.querySelector('#edit-type').value;
   if(q.kind==='no_link'||q.kind==='pool'){closeModal();render();toast('演示修改已保存；原有未匹配原因继续保留。');}
   else complete(q.id,'演示资料已保存，已打开下一题。');break;
 }
 case 'save-type':{
   const value=document.querySelector('#existing-type').value;
   if(!value){toast('当前保留未归类，题目继续留在新题型储备。');break;}
   complete(b.dataset.id,'演示题型已保存，已打开下一题。');break;
 }
 case 'simulate-ai':{
   const sample=createData('mixed');
   s.data.ai=[];
   s.data.manual.push({...sample.manual[2],id:900,no:'7',paper:'示例 · 八上第一章单元练习',reason:'补齐后仍找不到合适的关键步骤关联，需要核对。'});
   s.data.pool.push({...sample.pool[0],id:901,no:'8',eligible:true});
   s.result='本次模拟补齐：10 题已完成，1 题转入新题型储备，1 题需要你处理。';
   s.mode='manual';s.filter='all';render();openModal('ai-done');break;
 }
 case 'simulate-report':s.reportDone=true;closeModal();toast('已模拟完成本场整理；未发起任何模型请求。');break;
 case 'pool':openModal(s.poolProposed?'pool-review':'pool');break;
 case 'simulate-pool':s.poolProposed=true;render();openModal('pool-review');break;
 case 'publish-pool':{
   if(!document.querySelector('#publish-check').checked)break;
   const ids=s.data.pool.filter(q=>q.eligible).slice(0,4).map(q=>q.id);s.data.pool=s.data.pool.filter(q=>!ids.includes(q.id));s.poolProposed=false;
   closeModal();render();toast('已模拟发布 1 个新题型，4 道题完成归类；其余题保留。');break;
 }
 case 'candidate':case 'review-candidate':case 'standard':case 'new-words':case 'basket':openModal(b.dataset.action);break;
 }
});
document.querySelector('#tools-toggle').addEventListener('click',event=>{
 const panel=document.querySelector('#preview-controls');panel.hidden=!panel.hidden;event.currentTarget.setAttribute('aria-expanded',String(!panel.hidden));document.documentElement.style.setProperty('--preview-h',panel.hidden?'30px':'44px');
});
render();
