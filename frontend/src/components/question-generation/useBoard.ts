import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { generation as api, type BoardCard, type BoardState, type Content, type FigureTarget, type History, type Params, type Plan, type Source } from '../../api/question-generation'
import { useAssemblyStore } from '../../stores/assembly'

export function useBoard() {
  const route = useRoute()
  const router = useRouter()
  const basket = useAssemblyStore()
  const stage = ref<HTMLElement>()
  const state = ref<BoardState>({cards: [], layout: {}, modifiers: [], revision: 0, runs: [], model: null})
  const selected = ref('')
  const active = computed(() => state.value.cards.find(c => c.id === selected.value))
  const pending = computed(() => state.value.runs.filter(r => ['queued','running'].includes(r.status)))
  const running = computed(() => pending.value.find(r => r.phase !== 'check'))
  const adoption = (c:BoardCard) => state.value.runs.find(r =>
    r.adopt && r.card_id === c.id && r.version === c.version)
  const adopting = (c:BoardCard) => pending.value.some(r => r.card_id === c.id && r.phase === 'check')
  function problem(c:BoardCard) {
    const run = adoption(c)
    if (c.question_id && (!run?.basket || basket.draft.basket_ids.includes(c.question_id))) return ''
    if (run?.status === 'unknown') return '请求结果未知，请在生题记录中核实，暂不重复发送'
    if (run?.status === 'cancelled') return '采用已停止'
    return run?.items[0]?.error || (run?.status === 'failed' ? '采用中断，已保留草稿' : '')
  }
  function stageLabel(c:BoardCard) {
    const run = adoption(c)
    if (run?.status === 'queued') return '排队中'
    if (run?.stage === 'links') return '关联知识'
    if (run?.stage === 'analysis') return '正在标注'
    return '正在复核'
  }
  const pane = ref('')
  const notice = ref('')
  const busy = ref(false)
  const sources = ref<Source[]>([])
  const term = ref('')
  const onlyAI = ref(false)
  const library = ref(false)
  const answers = ref<string[]>([])
  const target = ref<Record<string,string>>({})
  const selectionKey = 'math-board.target-ids'
  watch(target, ids => {
    try { sessionStorage.setItem(selectionKey, JSON.stringify(ids)) } catch { /* Storage is optional. */ }
  }, {deep:true})
  const edit = ref<Content>()
  const history = ref<History>()
  const preview = ref<Plan>()
  const phase = ref('')
  const zoom = ref(1), x = ref(0), y = ref(0)
  const ink = ref<number[][][]>([])
  const pen = ref(false)
  const token = ref('')
  let timer: number | undefined, poll: number | undefined, disposed = false
  let writing: Promise<void> = Promise.resolve()
  let drag: {x:number; y:number; left:number; top:number; id:string; pen:boolean} | null = null

  function error(e: unknown) {
    notice.value = e instanceof Error ? e.message : '操作未完成，请重新加载'
  }
  async function act(work: () => Promise<void>) {
    if (busy.value) return
    busy.value = true
    notice.value = ''
    try { await flush(); await work() } catch (e) { error(e) } finally { busy.value = false }
  }
  function persist() {
    timer = undefined
    const data = {x:x.value,y:y.value,zoom:zoom.value,ink:ink.value.map(s => s.slice()),
      points:state.value.cards.map(c => ({id:c.id,x:c.x,y:c.y}))}
    writing = writing.then(async() => {
      const saved = await api<{revision:number}>('board',{...data,revision:state.value.revision},'PATCH')
      state.value.revision = saved.revision
    }).catch(error)
  }
  function later() {
    clearTimeout(timer)
    timer = window.setTimeout(persist, 350)
  }
  function flush() {
    if (timer !== undefined) { clearTimeout(timer); persist() }
    return writing
  }
  let readTicket = 0
  async function load(restore = false) {
    clearTimeout(poll)
    const ticket = ++readTicket
    const fresh = await api<BoardState>('board')
    if (disposed || ticket !== readTicket) return
    const refreshBasket = fresh.runs.some(run => run.basket && run.status === 'done'
      && state.value.runs.find(prev => prev.id === run.id)?.status !== 'done')
    state.value = fresh
    if (restore) {
      try {
        const saved = JSON.parse(sessionStorage.getItem(selectionKey) || '{}')
        for (const card of fresh.cards) {
          const choice = card.targets.find(t => t.id === saved?.[card.id])
          if (choice) target.value[card.id] = choice.id
        }
      } catch { /* Ignore unavailable or obsolete session data. */ }
      const layout = fresh.layout
      zoom.value = layout.zoom ?? 1; x.value = layout.x ?? 0; y.value = layout.y ?? 0
      ink.value = layout.ink ?? []
    }
    if (pending.value.length) poll = window.setTimeout(reloadRun, 600)
    if (refreshBasket && await basket.whenSaved()) await basket.load()
  }
  async function reloadRun() {
    if (busy.value || drag) { poll = window.setTimeout(reloadRun, 400); return }
    try {
      const r = running.value
      await flush()
      await load()
      if (!running.value && r && !pane.value && !busy.value && !disposed) {
        const run = state.value.runs.find(i => i.id === r.id)
        if (run?.status === 'done' || run?.status === 'partial') {
          const c = state.value.cards.find(i => i.id === run.items.find(t => t.card_id)?.card_id)
          if (c) { await nextTick(); focus(c) }
          notice.value = run.status === 'partial' ? '部分题目未通过校验，已保留成功题目' : ''
        } else notice.value = run?.status === 'unknown' ? '费用待核实，请勿重复提交' : run?.items[0]?.error || '任务未完成，请查看任务记录'
      }
    } catch(e) {
      error(e)
      if (!disposed && pending.value.length) poll = window.setTimeout(reloadRun, 2200)
    }
  }
  function close() { pane.value = ''; preview.value = undefined; edit.value = undefined }
  function select(c: BoardCard) {
    if (c.id !== selected.value) { close(); selected.value = c.id }
  }
  function focus(c: BoardCard, room = false) {
    select(c)
    if (!stage.value) return
    const w = stage.value.clientWidth - (room ? 397 : 0)
    const h = stage.value.clientHeight
    const height = c.content.figures ? (document.getElementById('math-'+c.id)?.offsetHeight ?? 550) : 390
    zoom.value = Math.max(.45, Math.min(1, (w-70)/500, (h-126)/height))
    x.value = Math.max(24, (w-500*zoom.value)/2) - c.x*zoom.value
    y.value = Math.max(48, (h-height*zoom.value-30)/2) - c.y*zoom.value
    later()
  }
  async function show(c: BoardCard) {
    select(c)
    if (answers.value.includes(c.id)) {
      answers.value = answers.value.filter(i => i !== c.id)
      return
    }
    answers.value.push(c.id)
    await nextTick()
    const card = document.getElementById('math-'+c.id)
    if (!card || !stage.value || selected.value !== c.id) return
    // Make space for the answer only in its aligned column. Leave hand-placed cards alone.
    const scroll = card.querySelector('.gen-text')
    if (scroll && c.content.figures?.explanation) scroll.scrollTop = scroll.scrollHeight
    const below = state.value.cards.filter(item => item.x === c.x && item.y > c.y).sort((a,b) => a.y-b.y)
    let bottom = c.y + card.offsetHeight + 76
    for (const item of below) {
      if (item.y >= bottom) break
      item.y = bottom
      bottom += (document.getElementById('math-'+item.id)?.offsetHeight ?? 320) + 76
    }
    // Pan only as far as necessary to keep the answer and adoption actions visible.
    const w = stage.value.clientWidth - (pane.value ? 410 : 0)
    const h = stage.value.clientHeight
    const z = Math.max(.25, Math.min(zoom.value, (w-56)/card.offsetWidth, (h-120)/card.offsetHeight))
    const left = Math.max(22, Math.min(c.x*zoom.value+x.value, w-card.offsetWidth*z-32))
    const top = Math.max(48, Math.min(c.y*zoom.value+y.value, h-card.offsetHeight*z-72))
    x.value = left-c.x*z
    y.value = top-c.y*z
    zoom.value = z
    later()
  }
  let searchNo = 0
  async function search() {
    const seq = ++searchNo
    try {
      const response = await api<{items:Source[]}>('sources?term='+encodeURIComponent(term.value)+'&generated='+onlyAI.value)
      if (seq === searchNo) sources.value = response.items
    } catch (e) { error(e) }
  }
  async function add(id:number, position?:number[]) {
    const res = await api<{card:string}>('sources',{id,x:position?.[0] ?? 80,y:position?.[1] ?? 80+state.value.cards.length*390})
    await load()
    library.value = false
    const c = state.value.cards.find(item => item.id === res.card)
    if (c) { if (position) select(c); else focus(c) }
  }
  function panel(c: BoardCard, name: string) {
    select(c)
    library.value = false
    pane.value = name
    if (name === 'edit') edit.value = JSON.parse(JSON.stringify(c.content))
    if (name === 'history') {
      history.value = undefined
      void api<History>('history/'+c.id).then(h => {if (selected.value === c.id) history.value = h}).catch(error)
    }
    if (['options','edit','review','history','figure'].includes(name)) focus(c,true)
  }
  const refOf = (c: BoardCard) => ({card:c.id,version:c.version})
  function decide(c: BoardCard, action:string) {
    void act(async () => {
      await api('decisions',{...refOf(c),action,draft:action==='edit'?edit.value:undefined})
      if (pane.value !== 'review' || action !== 'review') close()
      await load()
      if (action === 'edit') notice.value = '新版本已保存，请重新核对'
    })
  }
  function prepare(c: BoardCard, type:string, params?:Params, repair=false, figure_target?: FigureTarget, instruction?: string) {
    void act(async() => {
      select(c)
      phase.value = type
      const plan = await api<Plan>('plans',{...refOf(c),phase:type,params,target:target.value[c.id] || null,repair,figure_target,instruction})
      preview.value = plan
      token.value = crypto.randomUUID().replaceAll('-','')
      pane.value = 'confirm'
    })
  }
  function send() {
    const plan = preview.value
    if (!plan) return
    void act(async () => {
      const payload = {id:plan.id,plan_hash:plan.plan_hash}
      const confirm = await api<{confirmation_id:string}>('confirm',payload)
      try {
        await api('runs',{...payload,...confirm,submit_token:token.value})
      } catch (failure) {
        try { await api('submitted?submit_token='+token.value) } catch { throw failure }
      }
      close()
      await load()
      if (!running.value) {
        const last = state.value.runs.find(r => r.id === plan.id)
        const child = state.value.cards.find(c => c.id === last?.items[0]?.card_id)
        if (child) {
          focus(child)
        } else pane.value = 'runs'
      }
    })
  }
  function adopt(c:BoardCard, withBasket:boolean) {
    if (c.question_id || c.result?.passed) { publish(c,withBasket); return }
    if (c.result || adopting(c) || !state.value.model || adoption(c)?.status==='unknown') return
    void act(async () => {
      if (withBasket && !(await basket.whenSaved())) throw new Error('请先解决组卷篮保存冲突')
      const submit_token = crypto.randomUUID().replaceAll('-','')
      try {
        await api('adoptions',{...refOf(c),basket:withBasket,model:state.value.model,submit_token})
      } catch (failure) {
        try { await api('submitted?submit_token='+submit_token) } catch { await load(); throw failure }
      }
      if (selected.value === c.id) close()
      await load()
    })
  }
  function publish(c:BoardCard, withBasket:boolean) {
    void act(async () => {
      let id = c.question_id
      if (!id) {
        const res = await api<{id?:number;duplicate?:number}>('publications', refOf(c))
        if (!res.id) { notice.value = '题库已有相同题面 #'+res.duplicate+'，请核对答案后选用原题'; return }
        id = res.id
        await load()
      }
      notice.value = '已入库 · 题号 '+id
      if (withBasket) {
        if (!await basket.whenSaved()) throw new Error('题目已入库，请先解决组卷篮保存冲突')
        await basket.load()
        if (basket.loadState === 'error' || (!basket.draft.basket_ids.includes(id) && !(await basket.addQuestions([id])))) {
          notice.value += '，入篮未完成，请重试。'+basket.message
          return
        }
        notice.value += ' · 已加入组卷篮'
      }
      close()
    })
  }
  function coord(e: MouseEvent) {
    const box = stage.value!.getBoundingClientRect()
    return [(e.clientX-box.left-x.value)/zoom.value,(e.clientY-box.top-y.value)/zoom.value]
  }
  function start(e: PointerEvent, c?: BoardCard) {
    if (e.button !== 0 || busy.value || (e.target as Element).closest('button,select,a,input,textarea,details')) return
    if (c) select(c)
    else { close(); library.value = false }
    const draw = !c && pen.value
    drag = {x:e.clientX,y:e.clientY,left:c?.x ?? x.value,top:c?.y ?? y.value,id:c?.id ?? '',pen:draw}
    if (draw) ink.value.push([coord(e)])
    stage.value?.setPointerCapture(e.pointerId)
  }
  function move(e:PointerEvent) {
    if (!drag) return
    if (drag.pen) { ink.value.at(-1)?.push(coord(e)); return }
    const c = state.value.cards.find(item => item.id === drag?.id)
    const dx = e.clientX-drag.x, dy = e.clientY-drag.y
    if (c) { c.x = drag.left + dx/zoom.value; c.y = drag.top + dy/zoom.value }
    else { x.value = drag.left+dx; y.value = drag.top+dy }
  }
  function end(e:PointerEvent) {
    if (!drag) return
    // The last pointermove can be coalesced into pointerup on a fast drag.
    if (e.type === 'pointerup') move(e)
    drag = null
    later()
  }
  function scale(change:number, e?: WheelEvent) {
    const el = stage.value!
    const box = el.getBoundingClientRect()
    const cx = e ? e.clientX-box.left : el.clientWidth/2
    const cy = e ? e.clientY-box.top : el.clientHeight/2
    const z = Math.max(.25,Math.min(2, zoom.value * change))
    x.value = cx-(cx-x.value)*z/zoom.value; y.value = cy-(cy-y.value)*z/zoom.value
    zoom.value = z; later()
  }
  function arrange() {
    const depth = new Map<string,number>(), counts = new Map<number,number>()
    for (const c of state.value.cards) {
      const column = c.parent_id ? (depth.get(c.parent_id) ?? 0)+1 : 0
      depth.set(c.node_id,column)
      c.x = column*610; c.y = counts.get(column) ?? 0
      counts.set(column,c.y+(document.getElementById('math-'+c.id)?.offsetHeight ?? 320)+76)
    }
    zoom.value = .75; x.value = 65; y.value = 65; later()
  }
  function keys(e: KeyboardEvent) {
    if (e.key === 'Escape') { close(); library.value = false; return }
    if ((e.target as Element)?.closest('textarea,input,select,button,[contenteditable]') || pane.value || !active.value) return
    if (['j','k','ArrowDown','ArrowUp'].includes(e.key)) {
      const cards = state.value.cards
      const c = cards[cards.indexOf(active.value)+(['j','ArrowDown'].includes(e.key)?1:-1)]
      if (c) focus(c)
    } else if (e.key===' ' && !active.value.question_id) {
      e.preventDefault()
      show(active.value)
    }
  }
  onMounted(async () => {
    window.addEventListener('keydown', keys)
    await act(async () => {
      await load(true)
      await nextTick()
      const id = Number(route.query.source)
      if (id) await add(id)
      else if (route.query.card) {
        const c = state.value.cards.find(c => c.id === route.query.card)
        if (c) {
          if (route.query.target && c.targets.some(t=>t.id===route.query.target)) {
            target.value[c.id] = String(route.query.target)
            panel(c,'options')
          } else {
            focus(c)
            if (route.query.target) notice.value = '讲评错因已更新，请重新选择'
          }
        }
      } else if (!selected.value) {
        // 题卡先于组卷篮完成加载。等待期间教师可能已经打开另一张题卡的标注。
        selected.value = state.value.cards[0]?.id ?? ''
      }
      if (id || route.query.card) await router.replace({path:'/question-generation'})
      if (!state.value.cards.length) library.value = true
    })
    void search()
    if (basket.loadState !== 'loading' && await basket.whenSaved()) void basket.load()
  })
  onBeforeUnmount(() => {
    disposed = true; clearTimeout(poll); window.removeEventListener('keydown',keys)
    void flush()
  })
  return { stage,state,active,selected,running,pane,busy,library,sources,term,onlyAI,target,notice,preview,phase,
    history,edit,basket,answers,pen,ink,x,y,zoom,act,load,add,coord,focus,select,show,close,search,panel,
    decide,prepare,send,publish,adopt,adoption,adopting,problem,stageLabel,pending,start,move,end,scale,later,arrange }
}
