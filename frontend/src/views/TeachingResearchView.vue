<script setup lang="ts">
import { vSelectInput } from '../lib/utils'
import { Option as TOption } from 'tdesign-vue-next'
import TSelect from '../components/design-system/AppSelect.vue'
import AppClassFilter from '../components/design-system/AppClassFilter.vue'
import { ClipboardCheck } from '@lucide/vue'
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { paperReviewApi, type PaperReview, type PaperMark } from '../api/paper-review'
import { fetchSessions, type SessionSummary } from '../api/sessions'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import PaperHero from '../components/paper-review/PaperHero.vue'
import PaperScatter from '../components/paper-review/PaperScatter.vue'
import PaperTable from '../components/paper-review/PaperTable.vue'
import PaperCoverage from '../components/paper-review/PaperCoverage.vue'
import { displayRate, dots, pct, rules } from '../components/paper-review/display'
import '../components/paper-review/paper-review.css'

const route = useRoute(), router = useRouter()
const sessions = ref<SessionSummary[]>([]), selected = ref<number | null>(null)
const review = ref<PaperReview | null>(null), cls = ref(''), loading = ref(true), error = ref('')
const table = ref<InstanceType<typeof PaperTable> | null>(null)
let controller: AbortController | null = null, request = 0, alive = true
function message(e: unknown) { return e instanceof Error ? e.message : '读取失败，请重试。' }
async function initialize() {
  error.value = ''; loading.value = true
  try {
    const all = await fetchSessions()
    if (!alive) return
    sessions.value = all.filter(s=>s.has_results !== false).sort((a,b)=>(b.updated_at ?? b.created_at ?? '').localeCompare(a.updated_at ?? a.created_at ?? '') || b.id-a.id)
    const requested = Number(route.query.session)
    selected.value = sessions.value.find(s=>s.id===requested)?.id ?? sessions.value[0]?.id ?? null
    if (selected.value == null) loading.value = false
  } catch (e) { if (alive) { error.value = message(e); loading.value = false } }
}
async function load(session: number | null) {
  const current = ++request
  controller?.abort(); controller = new AbortController()
  review.value = null; cls.value = ''; error.value = ''
  if (session == null) { loading.value = false; return }
  loading.value = true
  try {
    const data = await paperReviewApi.get(session,controller.signal)
    if (current !== request || !alive) return
    review.value = data
    void router.replace({query:{...route.query,session:String(session)}})
  } catch (e) { if (current===request && alive) error.value=message(e) }
  finally { if (current===request && alive) loading.value=false }
}
function watchEntries(kind: PaperMark) { const data=review.value; return data ? data.review_lists[kind].flatMap(entry=> { const item=data.items.find(i=>i.id===entry.id); return item ? [{...entry,item}] : [] }) : [] }
async function go(id: string) { await nextTick(); await table.value?.go(id) }
watch(selected,load)
onMounted(initialize)
onBeforeUnmount(()=>{alive=false; ++request; controller?.abort()})
</script>
<template>
  <main class="paper-review">
    <PageHeader title="教研提升"><template #navigation><nav class="page-tabs" aria-label="教研提升页面"><button type="button" class="is-active" aria-current="page"><ClipboardCheck :size="15" :stroke-width="2" aria-hidden="true" /><span>试卷评价</span></button></nav></template></PageHeader>
    <div class="pr-toolbar"><label>考试 <TSelect v-select-input class="app-select" :value="selected ?? undefined" @change="selected = typeof $event === 'number' ? $event : null" :disabled="!sessions.length" aria-label="选择考试"><TOption v-for="s in sessions" :key="s.id" :value="s.id" :label="(s.name)" /></TSelect></label>
      <AppClassFilter v-if="review" :model-value="cls" :classes="Object.keys(review.classes)" all-value=""
        aria-label="班级切换" @update:model-value="cls = $event ?? ''" /><span v-if="cls" class="pr-hint">仅题卡和表格的得分率按本班，其余按全场</span>
    </div>
    <div class="pr-content">
      <StatePanel v-if="loading" kind="loading" title="正在计算试卷评价" description="读取本场成绩、已保存错因和章节考情。" />
      <StatePanel v-else-if="error" kind="error" title="试卷评价暂时无法读取" :description="error" retry-label="重新读取" @retry="selected ? load(selected) : initialize()" />
      <StatePanel v-else-if="!review || review.status==='no_data'" kind="empty" title="暂无可评价的成绩" description="本页只评价有完整评分的参考学生。批改后再来查看。" />
      <template v-else>
        <FeedbackBanner v-if="review.small_sample" tone="warning" title="人数较少，区分度等指标仅供参考" />
        <PaperHero :key="review.session_id" :review="review" :cls="cls" @go="go" />
        <div class="pr-watch">
          <section v-for="kind in (['fix','keep'] satisfies PaperMark[])" :key="kind" class="pr-card"><header><h2>{{ kind==='fix' ? '可能要改的题' : '值得保留的题' }}</h2><span class="pr-hint">{{ review.review_lists[kind].length }} 题 · 从出题角度回看</span></header><div class="pr-watch-list" :class="{'is-empty':!review.review_lists[kind].length}">
            <template v-for="entry in watchEntries(kind)" :key="entry.id"><article class="pr-watch-row" tabindex="0" role="button" :aria-label="`${entry.id} ${entry.item.type_names.join('、') || '暂无题型'} ${entry.reason}`" @click="go(entry.id)" @keydown.enter="go(entry.id)" @keydown.space.prevent="go(entry.id)">
              <div class="pr-watch-question"><b>{{ entry.id }}</b><span class="pr-watch-type">{{ entry.item.type_names.join('、') || '暂无题型' }}</span></div>
              <span class="pr-watch-reason" :title="entry.reason">{{ entry.reason }}</span>
              <span class="pr-watch-rate"><span class="pr-bar"><i :style="{width:`${(displayRate(entry.item,cls)??0)*100}%`}"></i></span><small>{{ pct(displayRate(entry.item,cls)) }}</small></span><span class="pr-dots" :title="`区分度 ${entry.item.r_rest?.toFixed(2) ?? '数据不足'}`"><i v-for="n in 4" :key="n" :class="{filled:n<=dots(entry.item.r_rest)}"></i></span>
            </article></template>
            <p v-if="!review.review_lists[kind].length" class="pr-empty">{{ kind==='fix' ? '暂无需要优先核对的题。' : '暂无符合保留条件的题。' }}</p>
          </div></section>
        </div>
        <PaperScatter :key="`scatter-${review.session_id}`" :review="review" :cls="cls" @go="go" />
        <PaperTable :key="`table-${review.session_id}`" ref="table" :review="review" :cls="cls" />
        <PaperCoverage :key="`coverage-${review.session_id}`" :review="review" @go="go" />
        <footer class="pr-footer">
          <details class="pr-explanation">
            <summary>计算口径</summary>
            <p>本页依据本场学生作答，反映这批学生做这张卷的情况，不等于题目的绝对难度。</p>
            <p>题型显示题库整题主题型，小问沿用所属整题题型。大题得分率按小问分值加权，区分度用整题得分对其余题总分；逐小问区分度也剔除同一大题的全部小问。大题预估用整题难度。</p>
            <p>小问预估优先使用已保存的小问关联；没有关联时按考试小问顺序对应题库 part-n，没有小问难度时使用整题难度。分类、区分度、错法人数和需关注判定按全场计算。</p>
            <ul><li v-for="rule in rules" :key="rule">{{ rule }}</li></ul>
          </details>
        </footer>
      </template>
    </div>
  </main>
</template>
