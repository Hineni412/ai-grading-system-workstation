<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowLeft, BookOpen, Eye, GitFork, GripVertical, Layers, Minus, PenLine,
  Plus, Search, ShoppingBasket, Sparkles, Undo2, X } from '@lucide/vue'
import AppButton from '../components/design-system/AppButton.vue'
import QuestionHtmlBlock from '../components/question-bank/QuestionHtmlBlock.vue'
import BranchBuilder from '../components/question-generation/BranchBuilder.vue'
import BoardInspector from '../components/question-generation/BoardInspector.vue'
import { useBoard } from '../components/question-generation/useBoard'
import { figureNames, generation, type BoardCard } from '../api/question-generation'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatusBadge from '../components/design-system/StatusBadge.vue'
import AppSelect from '../components/design-system/AppSelect.vue'
import AppIconButton from '../components/design-system/AppIconButton.vue'
import BankViewTabs from '../components/question-bank/BankViewTabs.vue'
import QuestionBasketDrawer from '../components/question-bank/QuestionBasketDrawer.vue'
import { assemblyBasketOpen } from '../composables/workspace-dock'
import '../styles/question-bank.css'
import '../components/question-generation/board.css'

const router = useRouter()
const { stage,state,active,selected,running,pane,busy,library,sources,term,onlyAI,target,notice,preview,phase,
  history,edit,basket,answers,pen,ink,x,y,zoom,act,load,add,coord,focus,select,show,close,search,panel,
  decide,prepare,send,publish,adopt,adoption,adopting,problem,stageLabel,pending,start,move,end,scale,later,arrange } = useBoard()
const edges = computed(() => state.value.cards.flatMap(c => {
  const p = state.value.cards.find(k => k.node_id === c.parent_id && k.version === c.parent_version)
  if (!p) return []
  return [{ id:c.id, draft:c.state === 'draft', path: `M${p.x+500} ${p.y+136} C${p.x+566} ${p.y+136} ${c.x-66} ${c.y+136} ${c.x} ${c.y+136}` }]
}))
function scrollText(event: WheelEvent) {
  const text = event.currentTarget as HTMLElement
  if (!event.ctrlKey && text.scrollHeight > text.clientHeight) event.stopPropagation()
}
function drop(e: DragEvent) {
  const id = Number(e.dataTransfer?.getData('application/x-bank-question'))
  if (id > 0) void act(() => add(id,coord(e)))
}
function locate(id: string) {
  const c = state.value.cards.find(item => item.node_id === id || item.id === id)
  if (c) { close(); focus(c) } else notice.value = '该题已移出画布，仍可在题目链查看记录'
}
function branch(c: BoardCard) {
  if (c.state === 'draft') { notice.value = '请先保留这张草稿，再继续出题'; return }
  panel(c,'options')
}
function goBack() {
  if (window.history.state?.back) router.back()
  else void router.push('/question-bank')
}
</script>

<template>
  <section class="math-board" aria-label="数学 AI 生题白板">
      <PageHeader title="题库管理">
        <template #back><AppIconButton :icon="ArrowLeft" size="small" label="返回原页面" @click="goBack" /></template>
        <template #navigation><BankViewTabs tab="generate" /></template>
        <template #actions>
          <AppButton size="small" @click="pane='runs';library=false">生题记录</AppButton>
          <AppButton size="small" :variant="library?'secondary':'primary'" @click="library = !library; close(); search()"><template #leading><BookOpen :size="15" /></template>选母题</AppButton>
        </template>
      </PageHeader>
      <QuestionBasketDrawer v-model:open="assemblyBasketOpen" context="bank" />
      <div class="gen-canvas">
      <div class="gen-info"><StatusBadge tone="ai" :label="state.models ? '命题 · ' + state.models.question_generation : '命题模型未启用'" /><span>{{ state.cards.length }} 张题卡</span></div>
      <div ref="stage" class="gen-stage" :class="{ drawing: pen }"
        :style="{ backgroundPosition:x+'px '+y+'px',backgroundSize:26*zoom+'px '+26*zoom+'px' }"
        @dragover.prevent @drop.prevent="drop" @pointerdown="start($event)" @pointermove="move"
        @pointerup="end" @pointercancel="end" @wheel.prevent="scale(Math.exp(-$event.deltaY*.0015), $event)">
        <div class="gen-world" :style="{ transform:'translate('+x+'px,'+y+'px) scale('+zoom+')' }">
          <svg class="gen-edges" aria-hidden="true">
            <path v-for="edge in edges" :key="edge.id" :d="edge.path" :stroke-dasharray="edge.draft?'7 6':undefined" />
            <polyline v-for="(line,i) in ink" :key="i" :points="line.map(pt=>pt.join(',')).join(' ')" stroke="#e95f42" stroke-width="3" />
          </svg>
          <article v-for="(c,i) in state.cards" :id="'math-'+c.id" :key="c.id" class="gen-card"
            :style="{left:c.x+'px',top:c.y+'px'}" :class="{chosen:c.id===selected}"
            @pointerdown.stop="start($event,c)" @contextmenu.prevent="panel(c,'history')">
            <div class="gen-row grip">
              <GripVertical :size="16" />
              <b><component :is="c.parent_id?GitFork:BookOpen" :size="15" /> {{ c.parent_id ? '变式' : '母题' }} {{ i+1 }}</b>
              <span v-if="c.content.knowledgePoints.length" class="gen-kp">{{ c.content.knowledgePoints.join(' · ') }}</span>
              <div class="gen-spacer" />
              <button v-if="!c.question_id || c.content.figures" class="gen-draw" @click="panel(c,'figure')">配图</button>
              <button @click="panel(c,'history')">题目链 · v{{ c.version }}</button>
              <button :aria-label="'移出题卡 '+(i+1)" @click="panel(c,'remove')"><X :size="16" /></button>
            </div>
            <div class="gen-text" @pointerdown.stop="select(c)" @dblclick="!c.question_id && panel(c,'edit')"
              @wheel="scrollText">
              <div class="gen-meta">{{ c.content.type }}题 · {{ c.content.level }} <span v-if="c.question_id">题库 #{{ c.question_id }}</span></div>
              <QuestionHtmlBlock :text="c.content.stem" typeset-text />
              <img v-if="c.content.figures?.stem" class="gen-drawing" alt="题干图" draggable="false"
                :src="'/api/question-generation/figures/'+c.content.figures.stem.sha" @dblclick.stop="panel(c,'figure')" />
              <div v-for="o in c.content.options" :key="o.label"><QuestionHtmlBlock :text="o.label+'. '+o.text" typeset-text /></div>
              <div v-if="answers.includes(c.id)" class="gen-answer">
                <strong>参考答案</strong><QuestionHtmlBlock :text="c.content.answer || '暂无答案'" typeset-text />
                <QuestionHtmlBlock v-if="c.content.explanation" :text="c.content.explanation" typeset-text />
                <img v-if="c.content.figures?.explanation" class="gen-drawing" alt="解析图" draggable="false"
                  :src="'/api/question-generation/figures/'+c.content.figures.explanation.sha" @dblclick.stop="panel(c,'figure')" />
              </div>
              <p v-if="c.content.needsFigure && !c.content.figures?.stem && !c.content.figureErrors?.stem" class="gen-alert">需要题图 · 请确认图形条件</p>
              <p v-for="(reason,key) in c.content.figureErrors" :key="key" class="gen-alert">{{ figureNames[key] }}待补 · {{ reason }}</p>
              <p v-for="msg in c.content.checks" :key="msg.message" class="gen-alert">{{ msg.message }}</p>
              <div v-if="c.targets.length" class="gen-target" @dblclick.stop>
                <strong>本班错因</strong>
                <AppSelect v-model="target[c.id]" aria-label="本班错因" placeholder="选择错因（可选）" clearable
                  :options="c.targets.map(t=>({label:[t.part,t.label,t.count+' 人'].filter(Boolean).join(' · '),value:t.id}))" />
              </div>
            </div>
            <div v-if="problem(c)" class="gen-warning" role="status">{{ problem(c) }}</div>
            <div class="gen-row gen-actions">
              <StatusBadge v-if="adopting(c)" tone="info" :label="stageLabel(c)" />
              <StatusBadge v-else-if="c.question_id" tone="success" :label="c.run_id?'AI 已入库':'题库原题'" />
              <StatusBadge v-else-if="problem(c) || c.result?.passed===false" tone="warning" label="待处理" />
              <StatusBadge v-else tone="ai" :label="c.state==='draft'?'AI 草稿':'已保留'" />
              <AppButton size="small" variant="ghost" @click="show(c)"><template #leading><Eye :size="15" /></template>{{ answers.includes(c.id)?'收起':'答案' }}</AppButton>
              <template v-if="c.question_id">
                <AppButton v-if="c.result" size="small" variant="ghost" @click="panel(c,'review')">AI 标注</AppButton>
                <AppButton size="small" :disabled="basket.draft.basket_ids.includes(c.question_id)" @click="publish(c,true)"><template #leading><ShoppingBasket :size="15" /></template>{{ basket.draft.basket_ids.includes(c.question_id)?'已入篮':'加入组卷篮' }}</AppButton>
              </template>
              <template v-else-if="!adopting(c)">
                <AppButton size="small" variant="ghost" @click="panel(c,'edit')">编辑</AppButton>
                <AppButton v-if="c.result?.passed===false" size="small" @click="panel(c,'review')">查看分歧</AppButton>
                <AppButton v-else-if="adoption(c)?.status==='unknown'" size="small" @click="pane='runs'">核实记录</AppButton>
                <template v-else>
                  <AppButton size="small" :disabled="busy || !state.model" @click="adopt(c,true)">采用并入篮</AppButton>
                  <AppButton size="small" variant="primary" :disabled="busy || !state.model" @click="adopt(c,false)">采用入库</AppButton>
                </template>
              </template>
              <span v-else class="gen-hint">后台处理中，可继续审题</span>
            </div>
              <p v-if="!c.question_id && !adopting(c) && !c.result" class="gen-hint gen-cost">采用后{{ c.content.figures?.stem?'带题干图':'' }}独立验题，通过后标注入库 · 最多 3 次请求</p>
            <button class="gen-star" :aria-label="'继续出题 '+(i+1)" title="继续出题" @click="branch(c)"><Sparkles :size="19" /></button>
            <div v-if="selected===c.id && !pane && !adopting(c)" class="gen-quick gen-row">
              <template v-if="c.state==='draft'">
                <button @click="prepare(c,'replace')">换一道</button>
                <button @click="decide(c,'remove')">丢弃</button>
                <AppButton size="small" variant="ghost" @click="decide(c,'keep')">留作草稿</AppButton>
              </template>
              <template v-else>
                <button @click="branch(c)">变式方向</button><button @click="branch(c)">保持同档</button>
                <AppButton size="small" variant="primary" @click="branch(c)"><template #leading><Sparkles :size="15" /></template>继续出题</AppButton>
              </template>
            </div>
          </article>
        </div>
      </div>
      <div v-if="!state.cards.length" class="gen-empty"><Layers :size="42" /><h2>从一道母题开始</h2><p>从左侧题库拖到这里，选中题卡旁的 ✦ 继续出题。</p>
        <AppButton v-if="!library" @click="library=true; search()">打开题库</AppButton></div>
      <aside v-if="library" class="gen-panel gen-library">
        <header><BookOpen :size="17" /> 选择母题 <button @click="library=false"><X :size="18" /></button></header>
        <form @submit.prevent="search"><input v-model="term" aria-label="搜索母题" placeholder="搜题干或题库编号" /><button aria-label="搜索"><Search :size="17" /></button></form>
        <label><input v-model="onlyAI" type="checkbox" @change="search" /> 仅看 AI 变式</label>
        <div class="gen-list">
          <button v-for="item in sources" :key="item.id" draggable="true"
            @dragstart="$event.dataTransfer?.setData('application/x-bank-question',String(item.id))" @click="act(()=>add(item.id))">
            <b>#{{ item.id }} · {{ item.question_type || '题库题' }} {{ item.origin_type==='ai_variant'?'· AI 变式':'' }}</b>
            <QuestionHtmlBlock :text="item.preview" typeset-text />
          </button>
          <p v-if="!sources.length">没有找到题目，请更换关键词</p>
        </div>
      </aside>
      <aside v-if="pane==='options' && active" class="gen-panel gen-right">
        <BranchBuilder v-model:target="target[active.id]" :key="active.id" :card="active" :model="state.models?.question_generation ?? null" :directions="state.modifiers" :busy="busy || !!running"
          @close="close" @prepare="(p,r)=>active && prepare(active,'generate',p,r)" />
      </aside>
      <BoardInspector v-if="pane && pane!=='options'" :pane="pane" :phase="phase" :active="active" :busy="busy || !!running"
        v-model:edit="edit" :preview="preview" :history="history" :runs="state.runs" @close="close" @send="send" @locate="locate"
        @cancel="rid=>act(async()=>{await generation('runs/'+rid+'/cancel',{}); await load()})"
        @receive="rid=>act(async()=>{const r=await generation<{received:number}>('runs/'+rid+'/receive',{}); await load(); notice='本地接收 '+r.received+' 道，未调用模型'})"
        @decide="action=>active && decide(active,action)" @restore="value=>{edit=value; pane='edit'}"
        @draw="(key,text)=>active && prepare(active,'figure',undefined,false,key,text)"
        @revise="active && panel(active,'edit')" @publish="addBasket=>active && adopt(active,addBasket)" />
      <div v-if="notice" role="status" class="gen-notice">{{ notice }} <button @click="notice=''"><X :size="16" /></button></div>
      <nav class="gen-toolbar gen-row" aria-label="画布工具">
        <button aria-label="缩小" @click="scale(.85)"><Minus :size="16" /></button>{{ Math.round(zoom*100) }}%
        <button aria-label="放大" @click="scale(1.18)"><Plus :size="16" /></button>
        <button @click="arrange">整理画布</button>
        <button :aria-pressed="pen" @click="pen=!pen"><PenLine :size="16" />笔迹</button>
        <button :disabled="!ink.length" @click="ink.pop();later()"><Undo2 :size="16"/>撤笔</button>
        <button v-if="pending.length" @click="pane='runs'">处理中 {{ pending.length }}</button>
      </nav>
      </div>
  </section>
</template>
