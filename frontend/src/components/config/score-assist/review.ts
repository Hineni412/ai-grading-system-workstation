import {computed, inject, nextTick, onScopeDispose, provide, reactive, ref, shallowRef, watch,
  type InjectionKey, type Ref} from 'vue'
import {useConfigWorkspaceStore} from '../../../stores/config-workspace'
import {useConfirm} from '../../../composables/useConfirm'
import {requestScoreSuggestions, type ScoreSuggestion} from '../../../api/score-suggestions'
import {ApiError} from '../../../api/errors'
import {buildDraft} from './draft'
import {assemble, prepare, resolveSuggestion, sum, targets, type Packet, type Proposal, type Row, type Target} from './model'

interface Options {
  host: Ref<HTMLElement | null>
  valid: Ref<boolean>
  unavailable: Ref<boolean>
  flush: () => Promise<boolean>
  applied: Ref<boolean>
}
const key: InjectionKey<ReturnType<typeof useScoreReview>> = Symbol('score-review')
export function useReview() { return inject(key)! }

export function useScoreReview({host,valid,unavailable,flush,applied}:Options) {
  const store=useConfigWorkspaceStore()
  const {confirm}=useConfirm()
  const rows=computed(()=>applied.value ? (store.editor?.rows ?? []) : store.effectiveEditorRows)
  const all=computed(()=>targets(rows.value))
  const texts=ref<Record<string,string>>({}), lastClear=ref<Record<string,string>|null>(null)
  const selected=ref(''),open=ref(false),stage=ref<'notes'|'marked'>('notes')
  const busy=ref(false),showCompare=ref(false),error=ref('')
  const editor=ref<HTMLTextAreaElement|null>(null)
  const sent=shallowRef<{packet:Packet; result:ScoreSuggestion}[]>([])
  const skipped=ref(new Set<string>()),confirmed=ref(new Set<string>())
  const current=ref(0)
  let epoch=0
  let appliedRequest=''
  const target=computed(() => all.value.get(selected.value) ?? all.value.get(rows.value[0]?.row_id ?? '')!)
  const notes=computed(()=>Object.entries(texts.value).filter(([id,text])=>all.value.has(id)&&text.trim())
    .map(([id,text],i)=>({id,no:i+1,text:text.trim(),target:all.value.get(id)!})))
  const here=computed(()=>notes.value.find(n=>n.id===selected.value))
  const noteById=computed(()=>new Map(notes.value.map(n=>[n.id,n])))
  const manualIds=computed(()=>new Set([...rows.value.filter(r=>r.manual_score).map(r=>r.row_id),
    ...(applied.value ? [] : store.editorEdits.filter(e=>typeof e.score==='number'&&!e.suggested_score).map(e=>e.row_id))]))
  const protectedCount=computed(()=>[...manualIds.value].filter(id=>!noteById.value.has(id)).length)
  const prepared=computed(()=>prepare(notes.value,manualIds.value))
  const results=computed(()=>{
    const latest=new Map(rows.value.map(r=>[r.row_id,r]))
    return sent.value.map(({packet,result})=>resolveSuggestion(packet,result,latest,manualIds.value))
  })
  const currentItem=computed(()=>results.value[current.value]!)
  const proposed=computed(()=>results.value.filter(g=>!g.message&&!g.matched))
  const chosen=computed(()=>proposed.value.filter(g=>!skipped.value.has(g.id)&&(!g.conflict||confirmed.value.has(g.id))))
  const accepted=computed(()=>chosen.value.map(g=>g.id))
  const rowChanges=computed(()=>new Map(results.value.flatMap(g=>g.before.map(r=>[r.row_id,g] as const))))
  const base=computed(()=>sum(rows.value))
  const total=computed(()=>sum(assemble(rows.value,chosen.value)))
  const needsBank=computed(()=>chosen.value.some(g=>g.structural&&g.before.some(r=>r.evidence)))
  const canUndo=computed(()=>applied.value && !store.hasPendingSubmission && store.editor
    && JSON.stringify(store.buildSaveRequest())===appliedRequest)
  function clear() {
    epoch++; open.value=false; showCompare.value=false; busy.value=false; applied.value=false
    stage.value='notes'; texts.value={}; selected.value=''; sent.value=[]; current.value=0
    error.value='';lastClear.value=null;skipped.value.clear();confirmed.value.clear()
  }
  watch([()=>store.sessionId,()=>store.editor?.revision],([id,version],[oldId,oldVersion])=>{
    if(id===oldId&&version&&version===store.lastScoreRevision)return
    // A normal rule save may be required before sending the teacher's notes.
    // Keep their text, but never reuse proposals made against an older revision.
    if(id===oldId&&version&&oldVersion&&!applied.value&&store.saveStatus==='success'
      &&!store.savedStructureQuestionIds.length&&notes.value.length){
      const draft=Object.fromEntries(notes.value.map(n=>[n.id,n.text]))
      const wasOpen=open.value, first=here.value?.id??notes.value[0]!.id
      clear()
      texts.value=draft;selected.value=first;open.value=wasOpen
      return
    }
    clear()
  })
  onScopeDispose(()=>{epoch++})
  watch(()=>store.hasDirtyEditor,dirty=>{
    if(applied.value&&!dirty&&!store.hasPendingEditorSave)clear()
  })
  watch(()=>store.editorEdits.map(e=>[e.row_id,e.score] as const),(next,previous)=>{
    if (applied.value) return
    for(const [id,score] of next) {
      if (score===undefined||previous.some(([prev,value])=>prev===id&&score===value)) continue
      for(const g of results.value)if(g.before.some(r=>r.row_id===id))confirmed.value.delete(g.id)
    }
  })
  function locate(t: Target) {
    void nextTick(()=>{
      const el=[...host.value?.querySelectorAll<HTMLElement>('[data-row-id]')??[]].find(e=>e.dataset.rowId===t.rows[0]?.row_id)
      if(el)el.scrollIntoView?.({block:'center',behavior:'instant'})
    })
  }
  function annotate(id:string,focus=true,scroll=false) {
    if(!all.value.has(id)||busy.value||applied.value)return
    selected.value=id;open.value=true
    if(scroll)locate(all.value.get(id)!)
    if(focus)void nextTick(()=>editor.value?.focus({preventScroll:true}))
  }
  function toggle() {
    if (open.value) { open.value=false; return }
    if(!selected.value)selected.value=rows.value[0]?.row_id??''
    open.value=true
  }
  function write(text:string) {
    if(busy.value)return
    if(text)texts.value[selected.value]=text
    else delete texts.value[selected.value]
    lastClear.value=null;error.value=''
  }
  function remove(id?:string) {
    if (busy.value)return
    lastClear.value={...texts.value}
    if(id)delete texts.value[id]
    else texts.value={}
    error.value=''
  }
  function recover(){if(!busy.value&&lastClear.value){texts.value=lastClear.value;lastClear.value=null}}
  async function send() {
    if(busy.value||!valid.value||!notes.value.length||unavailable.value)return
    busy.value=true;error.value=''
    const active=epoch
    try {
      if(!await flush()||store.hasDirtyEditor||store.hasPendingSubmission||unavailable.value){
        if(active===epoch)error.value='请先保存当前评分依据，再发送批注。'
        return
      }
      if(active!==epoch||!store.editor||!store.sessionId)return
      const {packets,error:issue}=prepared.value
      if(issue){error.value=issue;return}
      const token=store.captureEditorContext()
      const count=packets.reduce((sum,p)=>sum+p.rows.length,0)
      if(!await confirm({title:'确认发送评分批注？',confirmLabel:'发送给 AI',
        message:`将发送 ${packets.length} 条批注及涉及的 ${count} 个评分点的评分依据。未单独批注的手改项不发送。最多请求模型 1 次，不自动重试，超时也可能计费。返回后由你核对，评分依据不会自动更改。`}))return
      if(active!==epoch||!store.isEditorContextCurrent(token)||!valid.value||unavailable.value||store.hasPendingSubmission)return
      const items=await requestScoreSuggestions(store.sessionId,store.editor.revision,packets.map(p=>p.request))
      if(active!==epoch)return
      if(!store.isEditorContextCurrent(token)||store.hasPendingSubmission||unavailable.value||!valid.value){
        error.value='生成期间赋分已变化，本次建议未应用。请核对批注后重新发送。';return
      }
      sent.value=packets.map((packet,i)=>({packet,result:items[i]!}))
      current.value=0;skipped.value.clear();confirmed.value.clear();stage.value='marked';open.value=true
      if(currentItem.value)locate(currentItem.value.target)
    } catch(e) {
      if(active===epoch)error.value=e instanceof ApiError && e.status===409
        ? '评分版本已变化或正在处理其他任务，请核对最新版本。'
        : e instanceof ApiError && e.status===422 ? '请检查批注范围、长度和内容，移除路径或外部链接。'
        : '未取得可用建议，已保留批注和分值。请求可能已计费，不会自动重试。'
    } finally {if(active===epoch)busy.value=false}
  }
  function choose(g:Proposal) {
    if(g.message||g.matched)return
    if(accepted.value.includes(g.id)){skipped.value.add(g.id);confirmed.value.delete(g.id)}
    else{skipped.value.delete(g.id);if(g.conflict)confirmed.value.add(g.id)}
    error.value=''
  }
  function setAll(on:boolean) {
    for(const g of proposed.value)if(accepted.value.includes(g.id)!==on&&(!on||!g.conflict))choose(g)
  }
  function jump(g:Proposal|undefined,scroll=true){
    if(!g)return
    current.value=results.value.findIndex(v=>v.id===g.id);open.value=true
    if(scroll)locate(g.target)
  }
  function inspect(g:Proposal){jump(g,false);showCompare.value=true}
  function backToPaper(){showCompare.value=false;if(currentItem.value)locate(currentItem.value.target)}
  function revise(g:Proposal){showCompare.value=false;stage.value='notes';annotate(g.id,true,true);error.value=''}
  function atRow(r:Row) {
    if(stage.value==='notes')annotate(r.row_id)
    else{const g=rowChanges.value.get(r.row_id);if(g)inspect(g)}
  }
  function part(r:Row){return all.value.get(r.row_id)?.parent}
  function count(r:Row) {
    const group=part(r)
    return notes.value.filter(n=>(n.target.parent??n.target).id===group?.id).length
  }
  function startGroup(r:Row){
    const group=part(r)
    if(!group)return
    if(stage.value==='notes')annotate(group.id)
    else jump(results.value.find(g=>(g.target.parent??g.target).id===group.id))
  }
  async function apply(){
    if(!chosen.value.length||!valid.value||unavailable.value||busy.value)return
    error.value=''
    if(!await flush()||store.hasDirtyEditor||store.hasPendingSubmission||unavailable.value){
      error.value='请先保存手动修改，再应用建议。';showCompare.value=false;return
    }
    if(!chosen.value.length||!valid.value||stage.value!=='marked')return
    try{
      const draft=buildDraft(rows.value,chosen.value)
      applied.value=true
      for(const cmd of draft.commands)store.addEditorCommand(cmd)
      for(const edit of draft.edits)store.updateEditor(edit)
      appliedRequest=JSON.stringify(store.buildSaveRequest())
      showCompare.value=false;open.value=false
    }catch(e){error.value=e instanceof Error?e.message:'无法应用，请检查建议。';showCompare.value=false}
  }
  function undo(){
    if(!canUndo.value)return
    store.discardEditorDraft();applied.value=false;open.value=true
  }
  const state=reactive({open,stage,selected,target,notes,texts,lastClear,valid,manualIds,protectedCount,here,
    results,current,currentItem,chosen,proposed,accepted,base,total,rowChanges,noteById,needsBank,
    error,busy,showCompare,unavailable,canUndo,undo,write,remove,recover,annotate,send,choose,setAll,
    jump,inspect,backToPaper,revise,apply,atRow,toggle,count,startGroup,
    storeEditor:(element:unknown)=>{editor.value=element as HTMLTextAreaElement|null}})
  provide(key,state)
  return state
}
