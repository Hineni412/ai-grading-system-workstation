<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import AppButton from '../design-system/AppButton.vue'
import type { PaperReview, PaperMark } from '../../api/paper-review'
import { paperRead } from '../results-center/entry-reads'
import StatePanel from '../design-system/StatePanel.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import PaperHero from './PaperHero.vue'
import PaperScatter from './PaperScatter.vue'
import PaperTable from './PaperTable.vue'
import PaperCoverage from './PaperCoverage.vue'
import { displayRate, dots, pct } from './display'
import './paper-review.css'

const props = defineProps<{ sessionId: number | null; revision?: number }>()
defineEmits<{ details: [] }>()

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
    const data = await paperRead.read(controller.signal, session)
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
          aria-label="班级切换" @update:model-value="cls = $event ?? ''" />
        <span v-if="review.status === 'ready'" class="pr-hint" aria-live="polite">{{ cls
          ? '题卡和表格的得分率按本班，其他评价指标按全场'
          : '当前显示全场得分率与评价指标' }}</span>
      </div>
      <div class="pr-content">
        <FeedbackBanner v-if="error && review" tone="warning" title="当前显示上次读取的试卷评价" :description="error" action-label="重新读取" @action="load(sessionId, true)" />
        <StatePanel v-if="loading && !review" kind="loading" title="正在计算试卷评价" description="读取本场成绩、已保存错因和章节考情。" />
        <StatePanel v-else-if="error && !review" kind="error" title="试卷评价暂时无法读取" :description="error" retry-label="重新读取" @retry="load(sessionId)" />
        <StatePanel v-else-if="!review || review.status==='no_data'" kind="empty" title="暂无可评价的成绩"
          description="试卷评价只统计评分完整的参考学生。请先核对成绩明细。">
          <template #actions><AppButton size="small" @click="$emit('details')">查看成绩明细</AppButton></template>
        </StatePanel>
        <template v-else>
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
        </template>
      </div>
    </template>
  </section>
</template>
