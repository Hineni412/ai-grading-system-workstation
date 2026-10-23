const requestedVariant=new URLSearchParams(location.search).get('variant');
const state={variant:variantInfo[requestedVariant]?requestedVariant:'A',stage:0,created:false,name:'示例月考',volume:'八年级上册',date:'2026-10-22',mode:'combined',files:{paper:null,answer:null,scores:null},parsed:false,analyzed:false,mapped:false,done:false,busy:false,error:'',cards:false};
let operationVersion=0;
const stageCopy=[['导入已有考试成绩','先建立考试，再依次准备试卷、核对分值和导入成绩。'],['准备本次试卷','上传后核对题目和答案，为本次成绩建立准确的题目对应。'],['分析并入库','核对范围后再开始分析，处理进度会留在当前步骤。'],['核对原卷分值','按照原卷确认各题满分，学生已有成绩保持原值。'],['导入已有成绩','查看成绩表、校正对应，然后保存本次考试成绩。']];
function sidebar(){return `<aside class="material-nav"><h3>本次导入材料</h3>${[['file','试卷与参考答案',state.parsed?'3 道演示题 · 已拆分':'DOCX / PDF',1],['sheet','学生成绩表',state.mapped?'3 名示例学生 · 已预览':'原卷分值核对后导入',4],['scan','答题卡（可选）','完成导入后可补传',5]].map(([ico,name,sub,stage])=>`<button class="nav-item ${state.stage===stage?'selected':''}" data-material="${stage}">${icon(ico)}<span><strong>${name}</strong><small>${sub}</small></span></button>`).join('')}<p>沿用当前考试配置流程。原型只调整“已有成绩导入”内容区。</p></aside>`}
function render(){
 document.body.className=`variant-${state.variant}`;
 const completed=[state.created,state.parsed,state.analyzed,state.scoreConfirmed,state.done];
 document.getElementById('steps').innerHTML=stepNames.map((name,i)=>`${i?'<span class="step-sep" aria-hidden="true"></span>':''}<button class="step ${i===state.stage?'current':completed[i]?'done':''}" data-stage="${i}" ${state.busy?'disabled':''} ${i===state.stage?'aria-current="step"':''}><span class="num">${completed[i]?icon('tick'):i+1}</span>${name}</button>`).join('');
 const [title,description]=stageCopy[state.stage];
 const content=[draftView,uploadView,analysisView,scoreReviewView,importView][state.stage]();
 document.getElementById('app').innerHTML=`<div class="context-line"><span class="section-label">导入已有考试成绩</span><span class="dot">/</span><span>${stepNames[state.stage]}</span><span class="prototype-hint">合成数据演示 · 普通批改考试保持现有结构</span></div><div class="work-intro"><div class="work-head"><div><h2>${title}</h2><p>${description}</p></div></div>${state.stage>0?context():''}</div><div class="work-layout">${state.variant==='B'?sidebar():''}<div>${content}<p class="after-note">${icon('info')}可点击顶部步骤查看后续页面。所有操作均为本地演示。</p></div></div>`;
 document.getElementById('variant-name').textContent=variantInfo[state.variant][0];
 document.getElementById('variant-note').textContent=variantInfo[state.variant][1];
 document.getElementById('prototype-state').textContent=`第 ${state.stage+1}/5 步 · ${state.error?'处理失败':state.busy?'处理中':state.done?'演示完成':state.parsed?'已拆题':'待操作'}`;
 const select=document.getElementById('exam-volume');if(select)select.value=state.volume;
}
function toast(message){const node=document.getElementById('notice');node.textContent=message;node.classList.add('visible');clearTimeout(toast.timer);toast.timer=setTimeout(()=>node.classList.remove('visible'),3500)}
function switchVariant(delta){const all=Object.keys(variantInfo);state.variant=all[(all.indexOf(state.variant)+delta+all.length)%all.length];const url=new URL(location.href);url.searchParams.set('variant',state.variant);history.replaceState(null,'',url);render()}
function sample(){if(state.stage===4){state.files.scores={name:'示例月考成绩.xlsx',size:'28 KB'}}else{state.stage=1;state.created=true;state.parsed=false;state.files.paper={name:state.mode==='combined'?'示例试卷与答案.docx':'示例试卷.docx',size:'1.3 MB'};if(state.mode==='separate')state.files.answer={name:'示例参考答案.pdf',size:'560 KB'}}state.error='';render()}
function begin(action){const current=++operationVersion;state.busy=true;state.error='';render();setTimeout(()=>{if(current!==operationVersion)return;state.busy=false;if(action==='upload')state.parsed=true;else state.analyzed=true;render();toast(action==='upload'?'演示拆题完成。请核对题干与答案。':'演示分析完成。未调用模型。')},950)}
function acceptFile(which,file){if(!file)return;const allowed=which==='scores'?/\.(xlsx|xls|csv)$/i:/\.(docx|pdf)$/i;if(!allowed.test(file.name)){toast(which==='scores'?'请选择 XLSX、XLS 或 CSV 文件。':'请选择 DOCX 或 PDF 文件。');return}if(file.size>200*1024*1024){toast('文件不能超过 200 MiB。');return}state.files[which]={name:file.name,size:file.size>=1024*1024?`${(file.size/1024/1024).toFixed(1)} MB`:`${Math.max(1,Math.round(file.size/1024))} KB`};state.error='';state.parsed=false;if(which==='scores')state.mapped=false;render();toast('仅读取文件名和大小。文件内容没有上传。')}
document.querySelectorAll('[data-icon]').forEach(node=>node.innerHTML=icon(node.dataset.icon));
document.querySelector('[data-action="prev-variant"]').innerHTML=icon('left');document.querySelector('[data-action="next-variant"]').innerHTML=icon('right');
document.addEventListener('click',event=>{
 const button=event.target.closest('button');if(!button||button.disabled)return;
 if(button.dataset.pick){document.getElementById(`file-${button.dataset.pick}`).click();return}
 if(button.dataset.stage){state.stage=Number(button.dataset.stage);if(state.stage>0)state.created=true;render();return}
 if(button.dataset.material){const target=Number(button.dataset.material);if(target===5){toast('答题卡在成绩导入后补传，用于作答诊断。');return}state.stage=target;render();return}
 if(button.dataset.mode){state.mode=button.dataset.mode;state.parsed=false;state.error='';render();return}
 switch(button.dataset.action){
 case 'prev-variant':switchVariant(-1);break;case 'next-variant':switchVariant(1);break;
 case 'create':{const form=document.getElementById('draft-form');if(!form.reportValidity())return;state.name=document.getElementById('exam-name').value.trim();if(!state.name)return;state.volume=document.getElementById('exam-volume').value;state.date=document.getElementById('exam-date').value;state.created=true;state.stage=1;render();break}
 case 'sample':sample();break;
 case 'fail':operationVersion++;state.busy=false;sample();state.error='parse';render();break;
 case 'retry':if(!state.files.paper){sample();return}begin('upload');break;
 case 'upload':begin('upload');break;case 'analyze':begin('analyze');break;
 case 'next':if(state.stage===3)state.scoreConfirmed=true;state.stage=Math.min(4,state.stage+1);render();break;
 case 'back':state.stage=Math.max(0,state.stage-1);render();break;
 case 'edit':state.stage=0;render();break;
 case 'replace':state.parsed=false;state.files.paper=null;state.files.answer=null;render();break;
 case 'map':state.mapped=true;render();toast('已显示合成预览，未读取所选成绩文件。');break;
 case 'save':state.done=true;render();break;
 case 'cards':state.cards=true;toast('正式流程：补传扫描 PDF 或图片 → 对应学生与题区 → 确认诊断范围。');break;
 case 'reset':operationVersion++;Object.assign(state,{stage:0,created:false,parsed:false,analyzed:false,scoreConfirmed:false,mapped:false,done:false,busy:false,error:'',files:{paper:null,answer:null,scores:null}});render();break;
 }
});
document.addEventListener('submit',event=>event.preventDefault());
document.addEventListener('change',event=>{if(event.target.matches('[data-file]'))acceptFile(event.target.dataset.file,event.target.files[0]);if(event.target.matches('.table-input')){const total=[...document.querySelectorAll('.table-input')].reduce((sum,input)=>sum+Math.max(0,Number(input.value)||0),0);document.getElementById('score-total').textContent=total}});
document.addEventListener('dragover',event=>{const zone=event.target.closest('[data-drop]');if(zone){event.preventDefault();zone.classList.add('dragging')}});
document.addEventListener('dragleave',event=>event.target.closest('[data-drop]')?.classList.remove('dragging'));
document.addEventListener('drop',event=>{const zone=event.target.closest('[data-drop]');if(zone){event.preventDefault();acceptFile(zone.dataset.drop,event.dataTransfer.files[0])}});
document.addEventListener('keydown',event=>{if(event.target.closest('input,textarea,select,[contenteditable]'))return;if(event.key==='ArrowLeft'){event.preventDefault();switchVariant(-1)}if(event.key==='ArrowRight'){event.preventDefault();switchVariant(1)}});
render();
