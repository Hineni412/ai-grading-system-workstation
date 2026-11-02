Object.assign(LiveReview,(()=>{
 const R=LiveReview,S=R.state;
 function offlineRuntime(){
  const slides=[...document.querySelectorAll('.export-slide')],menu=document.getElementById('offline-menu'),counter=document.getElementById('offline-counter');let index=0;
  function fit(){const host=document.querySelector('.offline-stage'),canvas=document.querySelector('.offline-canvas');const scale=Math.min(host.clientWidth/1280,host.clientHeight/720);canvas.style.transform=`translate(-50%,-50%) scale(${scale})`;}
  function show(i){index=Math.max(0,Math.min(slides.length-1,i));slides.forEach((s,n)=>s.hidden=n!==index);menu.value=String(index);counter.textContent=`${index+1} / ${slides.length}`;document.getElementById('offline-prev').disabled=index===0;document.getElementById('offline-next').disabled=index===slides.length-1;fit();}
  document.getElementById('offline-prev').addEventListener('click',()=>show(index-1));document.getElementById('offline-next').addEventListener('click',()=>show(index+1));menu.addEventListener('change',()=>show(Number(menu.value)));
  const zoom=document.getElementById('offline-zoom');document.addEventListener('click',e=>{const button=e.target.closest('[data-zoom]');if(button){zoom.querySelector('img').src=button.querySelector('img').src;zoom.showModal();}if(e.target.closest('[data-close-zoom]'))zoom.close();});
  document.addEventListener('keydown',e=>{if(e.target.closest('input,select,textarea')||zoom.open)return;if(e.key==='ArrowRight'||(e.code==='Space'&&!e.target.closest('button'))){e.preventDefault();show(index+1);}else if(e.key==='ArrowLeft'){e.preventDefault();show(index-1);}});
  new ResizeObserver(fit).observe(document.querySelector('.offline-stage'));show(0);
 }
 function offlineDocument(sections,entries){
  const css=[...document.styleSheets].flatMap(sheet=>{try{return [...sheet.cssRules].map(rule=>rule.cssText);}catch(_){return [];}}).join('\n');
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light"><title>${R.esc(S.data.title)} · 讲评课件</title><style>${css}
  .offline-shell{height:100vh;display:flex;flex-direction:column;background:var(--sidebar-bg)}.offline-top{display:flex;align-items:center;gap:14px;background:white;padding:12px 20px;border-bottom:1px solid var(--color-border-default);font-size:14px}.offline-top strong{font-weight:500}.offline-stage{flex:1;min-height:0;position:relative;margin:16px 24px;overflow:hidden}.offline-canvas{position:absolute;left:50%;top:50%;width:1280px;height:720px;transform-origin:center center;background:white;border:1px solid var(--color-border-default);border-radius:8px;overflow:hidden}.export-slide[hidden]{display:none}.export-slide{width:100%;height:100%}.offline-footer{display:flex;align-items:center;gap:12px;min-height:64px;padding:12px 20px;background:white;border-top:1px solid var(--color-border-default)}#offline-menu{max-width:62vw;min-width:300px}#offline-zoom{width:calc(100vw - 60px);max-height:calc(100vh - 60px);border:1px solid var(--color-border-default);border-radius:10px;padding:16px}#offline-zoom::backdrop{background:var(--color-overlay-mask)}#offline-zoom img{display:block;max-width:100%;max-height:80vh;margin:15px auto;object-fit:contain}.offline-spacer{flex:1}
  </style></head><body><main class="offline-shell"><header class="offline-top"><strong>${R.esc(S.data.title)}</strong><span>${R.esc(S.data.class_name||'全部班级')} · 独立 HTML 讲评课件</span><span class="offline-spacer"></span><span>← → 或空格逐步揭晓</span></header><div class="offline-stage"><div class="offline-canvas">${sections.join('')}</div></div><footer class="offline-footer"><button class="btn" id="offline-prev">上一步</button><span id="offline-counter" class="num"></span><button class="btn primary" id="offline-next">下一步</button><span class="offline-spacer"></span><label for="offline-menu">题目与讲解步骤</label><select id="offline-menu">${entries.map((e,i)=>`<option value="${i}">${R.esc(e)}</option>`).join('')}</select></footer></main><dialog id="offline-zoom"><button class="btn" data-close-zoom>关闭原卷大图</button><img alt="学生错答原卷题区"></dialog><script>(${offlineRuntime.toString()})();</script></body></html>`;
 }
 async function prepareExport(){if(S.exporting){R.toast('课件正在装配，请等待。');return;}const ids=R.chosenIds();if(!ids.length)return;S.exporting=true;const controller=new AbortController();S.exportController=controller;
  const progress=()=>R.dialog('装配独立 HTML 课件',`<div class="help-body"><h3 id="export-status">正在读取所选题目与原卷</h3><p>只装配已选择的讲评内容，不调用模型，不修改考试或题库。</p><p class="caption">课件先生成在浏览器内存中。只有点击“下载 HTML”才会保存文件。</p></div>`);
  progress();
  try{
   const sections=[],entries=[];let crops=0;
   for(let i=0;i<ids.length;i++){
    if(controller.signal.aborted)throw new DOMException('已取消装配','AbortError');const qid=ids[i],status=R.$('#export-status');if(status)status.textContent=`正在装配第 ${i+1}/${ids.length} 个评分项`;
    const item=S.item?.id===qid?S.item:await R.request('item',{session:S.data.session_id,class:S.data.class_name,q:qid},controller.signal);
    const selected=R.sample(item);let crop=null;
    if(selected?.crop){const res=await fetch(selected.crop,{signal:controller.signal});if(!res.ok)throw new Error(`第 ${R.qlabel(qid)} 题原卷不可用，请更换样本后导出。`);const blob=await res.blob();crop=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=reject;reader.readAsDataURL(blob);});crops++;}
    const practice=await R.request('candidates',{session:S.data.session_id,q:qid},controller.signal);
    if(controller.signal.aborted)throw new DOMException('已取消装配','AbortError');for(const f of R.frames(item)){
     const host=document.createElement('div');host.innerHTML=R.frameMarkup(item,f,{crop,candidate:practice.items[0],offline:true});R.math(host);
     for(const img of host.querySelectorAll('img')){if(img.src.startsWith('data:'))continue;const response=await fetch(img.src,{signal:controller.signal});if(!response.ok)throw new Error('题面配图不可用，请先核对原题。');const blob=await response.blob();img.src=await new Promise(resolve=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.readAsDataURL(blob);});}
     sections.push(`<section class="export-slide" ${sections.length?'hidden':''}>${host.innerHTML}</section>`);entries.push(`第 ${R.qlabel(qid)} 题 · ${f.label}`);
    }
   }
   const html=offlineDocument(sections,entries),check=new DOMParser().parseFromString(html,'text/html');const external=[...check.querySelectorAll('img[src]')].filter(img=>!img.getAttribute('src')?.startsWith('data:')).length+check.querySelectorAll('script[src],link[href]').length;if(external)throw new Error('课件仍有外部资源，未生成下载文件。');if(S.exportUrl)URL.revokeObjectURL(S.exportUrl);S.exportHtml=html;S.exportUrl=URL.createObjectURL(new Blob([html],{type:'text/html;charset=utf-8'}));
   R.dialog('HTML 课件已装配',`<div class="help-body"><h3>可以离开阅卷系统独立使用</h3><p>${ids.length} 个评分项 · ${sections.length} 个讲解画面 · ${crops} 份已选真实错答原卷</p><p>题面、所选原卷、公式、样式与逐步揭晓交互已内嵌。课堂预览与导出共用讲解步骤。</p><p class="unavailable">课件包含本次所选的真实题面与学生错答图。尚未保存到磁盘；核对系统内预览后，可由你下载。</p><p class="caption">资源核对：图片均已内嵌，外部脚本和样式为 0。没有自动发布、外发或生成训练证据。</p></div><footer class="dialog-footer">${R.btn('返回讲评','close-dialog')}${R.btn(R.icon('download')+'下载 HTML','download-export','primary')}</footer>`,'help-dialog');
  }catch(e){if(e.name==='AbortError'||controller.signal.aborted)return;R.dialog('课件尚未导出',`<div class="help-body"><p>${R.esc(e.message)}</p><p>原始资料保持原样。核对受影响题目后可以重新装配。</p></div><footer class="dialog-footer">${R.btn('返回核对','close-dialog','primary')}</footer>`);}
  finally{if(S.exportController===controller){S.exporting=false;S.exportController=null;}}
 }
 return {prepareExport};
})());
