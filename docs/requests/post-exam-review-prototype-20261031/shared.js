window.Review = (() => {
  const storeKey='TEST-post-exam-review-20261031-v1';
  let saved={};
  try { saved=JSON.parse(localStorage.getItem(storeKey)||'{}'); } catch (_) { /* Fresh demo. */ }
  const state={exam:'midterm',classId:'a',page:'prepare',module:'congruence',qid:'19.1',plans:{},notes:{},practice:[],audience:'class',targetQ:'',...saved};
  state.page='prepare';
  const ui={dialog:null,focus:null,distribution:'all',selectedAnswer:null,student:0,slide:0,revealed:{},showWrong:false,showNotes:false,lessonModule:null};
  const $=(selector)=>document.querySelector(selector);
  const escape=(s)=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const paths={book:'M4 4h6a3 3 0 0 1 3 3v14a4 4 0 0 0-4-2H4z M20 4h-4a3 3 0 0 0-3 3v14a4 4 0 0 1 4-2h3z',check:'m5 12 4 4L19 6',chevron:'m9 5 7 7-7 7',back:'m14 5-7 7 7 7',up:'m6 14 6-6 6 6',down:'m6 10 6 6 6-6',play:'m8 5 12 7-12 7z',close:'m6 6 12 12 M18 6 6 18',list:'M8 6h12 M8 12h12 M8 18h12 M3 6h.1 M3 12h.1 M3 18h.1',chart:'M4 4v16h16 M8 16v-5 M13 16V7 M18 16V3',pen:'m15 4 5 5-11 11-5 1 1-5z M13 6l5 5',info:'M12 11v6 M12 7h.01 M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0',eye:'M2 12s4-7 10-7 10 7 10 7-4 7-10 7-10-7-10-7 M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0',users:'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8 M22 21v-2a4 4 0 0 0-3-3.8 M16 3.2a4 4 0 0 1 0 7.6',arrow:'M4 12h16 m-6-6 6 6-6 6',grip:'M8 4h.01 M16 4h.01 M8 12h.01 M16 12h.01 M8 20h.01 M16 20h.01',expand:'M8 3H3v5 M16 3h5v5 M21 16v5h-5 M3 16v5h5',reset:'M3 10a9 9 0 1 1 1 7 M3 4v6h6',file:'M14 2H6v20h13V7z M14 2v6h5 M9 13h7 M9 17h7'};
  const icon=(name)=>`<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name]||paths.book}"></path></svg>`;
  const btn=(text,action,kind='',attrs='')=>`<button type="button" class="btn ${kind}" data-action="${action}" ${attrs}>${text}</button>`;
  const badge=(text,kind='')=>`<span class="badge ${kind}">${escape(text)}</span>`;
  const pct=(n,d)=>d?`${(n/d*100).toFixed(1)}%`:'—';
  function records(qid){return DEMO.records[qid].filter(r=>state.classId==='all'||r.student.classId===state.classId);}
  function stats(qid){const all=records(qid),valid=all.filter(r=>r.score!==null),lost=valid.filter(r=>r.status!=='correct');return {all,valid,lost,correct:valid.length-lost.length,unknown:all.length-valid.length,rate:valid.length?lost.length/valid.length:0};}
  function moduleStats(m){const list=m.ids.map(stats);return {lost:list.reduce((n,s)=>n+s.lost.length,0),valid:list.reduce((n,s)=>n+s.valid.length,0),unknown:list.reduce((n,s)=>n+s.unknown,0)};}
  function defaultOrder(){return [...DEMO.modules].sort((a,b)=>{const x=moduleStats(a),y=moduleStats(b);return y.lost/y.valid-x.lost/x.valid;}).map(m=>m.id);}
  function plan(){const key=state.exam+':'+state.classId;if(!state.plans[key])state.plans[key]={order:defaultOrder(),excluded:[]};return state.plans[key];}
  function ordered(){return plan().order.map(id=>DEMO.modules.find(m=>m.id===id));}
  function included(){return ordered().filter(m=>!plan().excluded.includes(m.id));}
  function items(){return included().flatMap(m=>m.ids.map(id=>DEMO.questions[id]));}
  function classLabel(){return state.classId==='all'?'两个班合并':state.classId==='a'?'八（1）班':'八（2）班';}
  function countStudents(){return DEMO.students.filter(s=>state.classId==='all'||s.classId===state.classId).length;}
  function persist(){try{localStorage.setItem(storeKey,JSON.stringify(state));return true;}catch(_){toast('浏览器未允许保存；本次操作仍可继续。');return false;}}
  let toastTimer;
  function toast(message){const el=$('#toast');el.textContent=message;el.classList.add('visible');clearTimeout(toastTimer);toastTimer=setTimeout(()=>el.classList.remove('visible'),3200);}
  function groups(qid){const map=new Map();stats(qid).lost.forEach(r=>{const key=r.answer||'未作答';if(!map.has(key))map.set(key,[]);map.get(key).push(r);});return [...map.entries()].map(([answer,rows])=>({answer,rows})).sort((a,b)=>b.rows.length-a.rows.length);}
  function causes(qid){const q=DEMO.questions[qid];return Object.entries(q.causes).map(([id,c])=>({id,...c,rows:stats(qid).lost.filter(r=>r.cause===id)})).filter(c=>c.rows.length).sort((a,b)=>b.rows.length-a.rows.length);}
  function figure(q){
    if(q.figure==='triangle')return `<svg class="math-figure" viewBox="0 0 300 210" role="img" aria-label="等腰三角形ABC，A在上，D为底边BC的中点，AD连接顶点与中点"><path d="M150 25 35 180h230z M150 25v155" fill="none" stroke="currentColor" stroke-width="2"></path><path d="m87 99 10 7 m106 0 10-7 M89 175v10 M211 175v10" stroke="currentColor" stroke-width="2"></path><g fill="currentColor" font-size="17"><text x="144" y="18">A</text><text x="15" y="198">B</text><text x="272" y="198">C</text><text x="143" y="202">D</text></g></svg>`;
    return '';
  }
  function question(q,answer=false){return `<div class="question-document"><p>${escape(q.stem)}</p>${q.options?`<div class="options">${q.options.map(x=>`<span>${escape(x)}</span>`).join('')}</div>`:''}<p>${escape(q.task)}</p>${figure(q)}${answer?`<div class="reference"><strong>参考答案</strong><p>${escape(q.answer)}</p></div>`:''}</div>`;}
  function note(q){return state.notes[q.id]??q.notes;}
  const api={state,ui,$,escape,icon,btn,badge,pct,records,stats,moduleStats,plan,ordered,included,items,classLabel,countStudents,persist,toast,groups,causes,figure,question,note,storeKey};
  return api;
})();
