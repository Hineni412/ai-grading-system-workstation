window.LiveReview=(()=>{
 const $=s=>document.querySelector(s),esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const state={data:null,page:'prepare',module:null,qid:null,item:null,loading:true,error:'',excluded:new Set(),notes:{},samples:{},slots:{},orders:{},frame:0,lessonIndex:0,details:false,lessonItems:[],exportUrl:null,exportHtml:null,chosen:[],subgroup:false};
 const paths={book:'M4 4h6a3 3 0 0 1 3 3v14a4 4 0 0 0-4-2H4z M20 4h-4a3 3 0 0 0-3 3v14a4 4 0 0 1 4-2h3z',back:'m14 5-7 7 7 7',next:'m9 5 7 7-7 7',up:'m6 14 6-6 6 6',down:'m6 10 6 6 6-6',play:'m8 5 12 7-12 7z',close:'m6 6 12 12 M18 6 6 18',info:'M12 11v6 M12 7h.01 M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0',check:'m5 12 4 4L19 6',download:'M12 3v12 m-5-5 5 5 5-5 M4 17v4h16v-4',eye:'M2 12s4-7 10-7 10 7 10 7-4 7-10 7-10-7-10-7 M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0',list:'M8 6h12 M8 12h12 M8 18h12 M3 6h.1 M3 12h.1 M3 18h.1',chart:'M4 4v16h16 M8 16v-5 M13 16V7 M18 16V3',link:'m10 13 4-4 M9 15l-2 2a3 3 0 0 1-4-4l5-5a3 3 0 0 1 4 0 M15 9l2-2a3 3 0 0 1 4 4l-5 5a3 3 0 0 1-4 0'};
 const icon=n=>`<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[n]||paths.book}"></path></svg>`;
 const btn=(text,a,c='',attrs='')=>`<button type="button" class="btn ${c}" data-a="${a}" ${attrs}>${text}</button>`;
 const badge=(s,c='')=>`<span class="badge ${c}">${esc(s)}</span>`;
 const pct=x=>Number.isFinite(x)?`${(x*100).toFixed(1)}%`:'—';
 const short=s=>String(s||'').split('｜').at(-1).replace(/^题型[·・：:]?/,'');
 const qlabel=id=>String(id).replace(/^Q/,'').replace(/\(P(\d+)\)/,'（$1）');
 const type=s=>({choice:'选择题',single_choice:'选择题',fill_blank:'填空题',fill_in_blank:'填空题',solution:'解答题',proof:'解答题',combined:'合并给分'})[s]||'解答题';
 const question=id=>state.data?.questions.find(q=>q.id===id);
 const module=id=>state.data?.modules.find(m=>m.id===(id||state.module));
 const ids=m=>state.orders[m.id]||m.ids;
 const included=()=>state.data.modules.filter(m=>!state.excluded.has(m.id));
 const chosenIds=()=>included().flatMap(ids);
 async function request(path,params={},signal){const res=await fetch(path+'?'+new URLSearchParams(params),{signal});const value=await res.json();if(!res.ok)throw new Error(value.message||'资料读取失败');return value;}
 let itemSequence=0,loadSequence=0;
 async function load(session,className=''){
  const sequence=++loadSequence;++itemSequence;if(state.exportUrl){URL.revokeObjectURL(state.exportUrl);state.exportUrl=null;state.exportHtml=null;}state.loading=true;state.error='';state.item=null;state.page='prepare';render();
  try{const loaded=await request('live',{...(session?{session}:{}),class:className});if(sequence!==loadSequence)return;state.data=loaded;state.excluded=new Set(state.data.modules.filter(m=>m.ids.length===1||m.needs_review).map(m=>m.id));state.orders={};state.samples={};state.slots={};state.notes={};state.chosen=[];
   const first=state.data.modules.filter(m=>m.ids.length>1&&!m.needs_review).sort((a,b)=>b.ids.length-a.ids.length)[0]||state.data.modules[0];state.module=first?.id;state.qid=first?.ids[0];state.loading=false;render();if(state.qid)await loadItem(state.qid);
  }catch(e){if(sequence===loadSequence){state.loading=false;state.error=e.message;render();}}
 }
 async function loadItem(qid){const seq=++itemSequence;state.qid=qid;state.item=null;state.error='';render();
  try{const value=await request('item',{session:state.data.session_id,class:state.data.class_name,q:qid});if(seq!==itemSequence)return;state.item=value;render();}catch(e){if(seq===itemSequence){state.error=e.message;render();}}
 }
 function sample(item=state.item){if(!item)return null;const selected=item.records.find(r=>r.key===state.samples[item.id]);if(selected)return selected;const lost=item.records.filter(r=>r.lost&&r.crop);const group=item.distribution?.groups?.find(g=>!g.blank);return (group&&lost.find(r=>group.student_ids.includes(r.key)))||lost.find(r=>r.failed_steps.length)||lost.find(r=>r.answer)||lost[0]||null;}
 function slot(item=state.item){return state.slots[item.id]||sample(item)?.failed_steps?.[0]?.step_id||item.points[0]?.id||'answer';}
 let timer;
 function toast(s){$('#toast').textContent=s;$('#toast').classList.add('visible');clearTimeout(timer);timer=setTimeout(()=>$('#toast').classList.remove('visible'),3300);}
 let dialogFocus;
 function dialog(title,body,c='help-dialog'){const d=$('#dialog');if(!d.open)dialogFocus=document.activeElement;d.className=`detail-dialog ${c}`;d.innerHTML=`<header class="dialog-header"><h2 id="dialog-title">${esc(title)}</h2>${btn(icon('close'),'close-dialog','icon-only','aria-label="关闭弹窗"')}</header>${body}`;if(!d.open)d.showModal();math(d);}
 function close(){if(state.exporting)state.exportController?.abort();$('#dialog').close();dialogFocus?.focus({preventScroll:true});}
 function math(root=document){if(!window.katex)return;root.querySelectorAll('.qm[data-latex]:not([data-done])').forEach(e=>{try{e.innerHTML=katex.renderToString(e.dataset.latex.replace(/[\u2000-\u200A\u202F\u205F]/g,' '),{output:'mathml',throwOnError:false});e.dataset.done='1';}catch(_){}});root.querySelectorAll('.math-text:not([data-done])').forEach(e=>{e.dataset.done='1';e.innerHTML=e.innerHTML.replace(/\\\((.+?)\\\)|\$([^$\n]+)\$/g,(_,a,b)=>katex.renderToString((a||b).replace(/[\u2000-\u200A\u202F\u205F]/g,' '),{output:'mathml',throwOnError:false}));});}
 function source(item){return `<div class="real-question math-text">${item.html||`<p>${esc(item.text).replaceAll('\n','<br>')}</p>`}${item.images.filter(i=>i.role==='question').map(i=>`<img src="${i.src}" alt="原题配图">`).join('')}</div>`;}
 function lessonNote(item){return state.notes[item.id]??item.analysis??'';}
 function render(){api.render?.();}
 const api={$,esc,state,icon,btn,badge,pct,short,qlabel,type,question,module,ids,included,chosenIds,request,load,loadItem,sample,slot,toast,dialog,close,math,source,lessonNote};return api;
})();
