<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import { paperReviewApi, type PaperReview, type PaperMark } from '../../api/paper-review'
import StatePanel from '../design-system/StatePanel.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import PaperHero from './PaperHero.vue'
import PaperScatter from './PaperScatter.vue'
import PaperTable from './PaperTable.vue'
import PaperCoverage from './PaperCoverage.vue'
import { displayRate, dots, pct, rules } from './display'
import './paper-review.css'

const props = defineProps<{ sessionId: number | null; revision?: number }>()

const review = ref<PaperReview | null>(null), cls = ref(''), loading = ref(true), error = ref('')
const table = ref<InstanceType<typeof PaperTable> | null>(null)
let controller: AbortController | null = null, request = 0, alive = true
function message(e: unknown) { return e instanceof Error ? e.message : '读取失败，请重试。' }
async function load(session: number | null, keepView = false) {
  const current = ++request
  controller?.abort(); controller = new AbortController()
  if (!keepView) { review.value = null; cls.value = '' }
  error.value = ''
  if (session == null) { loading.value = false; return }
  loading.value = true
  try {
    const data = await paperReviewApi.get(session, controller.signal)
    if (current !== request || !alive) return
    review.value = data
    if (cls.value && !Object.hasOwn(data.classes, cls.value)) cls.value = ''
  } catch (e) { if (current===request && alive) error.value=message(e) }
  finally { if (current===request && alive) loading.value=false }
}
function watchEntries(kind: PaperMark) { const data=review.value; return data ? data.review_lists[kind].flatMap(entry=> { const item=data.items.find(i=>i.id===entry.id); return item ? [{...entry,item}] : [] }) : [] }
async function go(id: string) { await nextTick(); await table.value?.go(id) }
watch([() => props.sessionId, () => props.revision], ([session], [previousSession]) => {
  void load(session, session === previousSession)
}, { immediate: true })
onBeforeUnmount(()=>{alive=false; ++request; controller?.abort()})
</script>
<template>
  <section class="paper-review" aria-label="试卷评价">
    <StatePanel v-if="sessionId === null" kind="empty" title="请先选择考试" description="在左侧栏“当前考试”中选择。" />
    <template v-else>
      <div v-if="review" class="pr-toolbar">
        <AppClassFilter :model-value="cls" :classes="Object.keys(review.classes)" all-value=""
          aria-label="班级切换" @update:model-value="cls = $event ?? ''" /><span v-if="cls" class="pr-hint">仅题卡和表格的得分率按本班，其余按全场</span>
      </div>
      <div class="pr-content">
        <FeedbackBanner v-if="error && review" tone="warning" title="当前显示上次读取的试卷评价" :description="error" action-label="重新读取" @action="load(sessionId, true)" />
        <StatePanel v-if="loading && !review" kind="loading" title="正在计算试卷评价" description="读取本场成绩、已保存错因和章节考情。" />
        <StatePanel v-else-if="error && !review" kind="error" title="试卷评价暂时无法读取" :description="error" retry-label="重新读取" @retry="load(sessionId)" />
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
    </template>
  </section>
</template>
