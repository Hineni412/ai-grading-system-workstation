<script setup lang="ts">
import { computed, ref, useTemplateRef, watch, watchEffect } from 'vue'
import { loadRouteLocation, useRouter } from 'vue-router'
import { openReviewEntry } from '../../api/review-entry'
import { Check, ChevronRight, CircleAlert, Columns2, Search } from '@lucide/vue'

import type { ResultsCenterQuestion } from '../../api/results-center'
import type { ReviewQuestionSummary } from '../../api/review'
import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { useResultsCenterStore } from '../../stores/results-center'
import { formatScore, isCompleteStudent, studentRate } from '../results-center/results-overview'
import { isSpotCheckScope, reviewSpotChecks, type SpotCheck, type SpotCheckScope } from '../review/spot-check'
import { pendingCount as questionPending } from '../review/review-status'
import ScanAnswerComparison from './ScanAnswerComparison.vue'
import type { InterventionState, InterventionSummary, OverviewFilter, ReviewOverviewPosition, ScanStageId } from './scan-stage'

const props = defineProps<{
  sessionId: number
  questions: ReviewQuestionSummary[]
  state: InterventionState
  summary: InterventionSummary
  returnPosition: ReviewOverviewPosition | null
}>()
const emit = defineEmits<{
  'select-stage': [id: ScanStageId]
  'position-restored': []
  retry: []
}>()

const router = useRouter()
// 从导航直接进入考试批改时也准备复核页面代码，仍按原规则在点击后取卷。
if (!document.hidden) void loadRouteLocation(router.resolve('/grading')).catch(() => {})
const resultsStore = useResultsCenterStore()
const overview = useTemplateRef<HTMLElement>('overview')

const interventionPending = computed(() => (
  props.summary.ungraded + props.summary.failed + props.summary.review
))

const pendingQuestions = computed(() => props.questions.filter(question => questionPending(question) > 0))
const firstPendingQuestionId = computed(() => (
  pendingQuestions.value[0]?.question_id ?? null
))

const OBJECTIVE_QUESTION_TYPES = new Set(['choice', 'single_choice', 'multi_choice', 'fill_blank'])
const examResults = computed(() => resultsStore.results?.session_id === props.sessionId ? resultsStore.results : null)
const resultsQuestions = computed(() => new Map<string, ResultsCenterQuestion>(
  (examResults.value?.questions ?? []).map((question) => [question.question_id, question]),
))
const resultsSummary = computed(() => examResults.value?.summary ?? null)
const spotChecks = computed(() => resultsStore.state === 'ready' && examResults.value
  ? reviewSpotChecks(props.questions, examResults.value.students) : [])
const resultsLoading = computed(() => !examResults.value
  && (resultsStore.state === 'idle' || resultsStore.state === 'loading'))
const resultsFailed = computed(() => !examResults.value
  && (resultsStore.state === 'error' || resultsStore.state === 'stale-error'))

watchEffect(() => {
  const element = overview.value
  const position = props.returnPosition
  if (!element || !position || props.state !== 'ready' || resultsLoading.value || resultsStore.state === 'loading') return
  const entry = position.questionId === null
    ? '[data-pending-review]'
    : `[data-question-tile="${CSS.escape(position.questionId)}"]`
  const spotCheck = position.spotCheck && !position.comparing && position.questionId !== null
    ? element.querySelector<HTMLElement>(`[data-spot-check="${CSS.escape(position.questionId)}"]`)
    : null
  const target = spotCheck ?? element.querySelector<HTMLElement>(entry)
    ?? element.querySelector<HTMLElement>('.review-status__headline')
  element.closest('.main-workspace')?.scrollTo({ top: position.scrollTop, behavior: 'instant' })
  target?.focus({ preventScroll: true })
  emit('position-restored')
}, { flush: 'post' })

interface ReviewTile {
  question: ReviewQuestionSummary
  spot?: SpotCheck
  pending: number
  status: string
  rate: number | null
  average: number | null
}
function reviewTile(question: ReviewQuestionSummary): ReviewTile {
  const results = resultsQuestions.value.get(question.question_id)
  const rate = results?.average_score != null && question.max_score > 0
    ? Math.min(100, Math.round((results.average_score / question.max_score) * 100))
    : null
  const pending = questionPending(question)
  const confirmed = question.teacher_confirmed_count ?? 0
  const spot = pending && activeFilter.value !== 'spot' ? undefined
    : spotChecks.value.find(row => row.questionId === question.question_id)
  return {
    question,
    spot,
    pending,
    status: spot ? `建议抽查 ${spot.sampleCount} 份` : pending > 0 ? `待处理 ${pending} 份`
      : confirmed > 0 ? `已确认 ${confirmed} 份` : question.ai_ready_count ? 'AI 已完成' : '',
    rate,
    average: results?.average_score ?? null,
  }
}
const filter = ref<OverviewFilter>('all')
const comparing = ref(false)
const selectedQuestion = ref<string | null>(null)
watch(() => props.sessionId, () => {
  comparing.value = false
  filter.value = 'all'
  selectedQuestion.value = null
})
watch(() => props.returnPosition, position => {
  if (!position) return
  filter.value = position.filter
  comparing.value = position.comparing
  selectedQuestion.value = position.questionId
}, { immediate: true })
const visibleFilters = computed(() => ([
  { key: 'all', label: '全部', count: props.questions.length },
  { key: 'pending', label: '待处理', count: pendingQuestions.value.length },
  { key: 'spot', label: '建议抽查', count: spotChecks.value.length },
] as const).filter(option => option.count > 0))
const activeFilter = computed(() => visibleFilters.value.find(option => option.key === filter.value)?.key ?? 'all')
const visibleTiles = computed(() => props.questions.map(reviewTile).filter(tile => {
  if (activeFilter.value === 'pending') return tile.pending > 0
  if (activeFilter.value === 'spot') return Boolean(tile.spot)
  return true
}))
const reviewRateGroups = computed(() => [
  { label: '客观题', tiles: visibleTiles.value.filter(tile => OBJECTIVE_QUESTION_TYPES.has(tile.question.question_type ?? '')) },
  { label: '解答题', tiles: visibleTiles.value.filter(tile => !OBJECTIVE_QUESTION_TYPES.has(tile.question.question_type ?? '')) },
].filter(group => group.tiles.length))
const comparison = computed(() => {
  if (!comparing.value) return null
  const tiles = visibleTiles.value
  return tiles.find(tile => tile.question.question_id === selectedQuestion.value)
    ?? tiles.find(tile => tile.pending) ?? tiles.find(tile => tile.spot) ?? tiles[0]
})
function scopeFor(tile: ReviewTile): 'all' | 'teacher_pending' | SpotCheckScope {
  if (activeFilter.value === 'spot' && tile.spot) return tile.spot.scope
  if (activeFilter.value === 'pending') return 'teacher_pending'
  return 'all'
}
function tileAriaLabel(tile: ReviewTile): string {
  const rateText = tile.rate === null ? '暂无得分率' : `得分率 ${tile.rate}%`
  return [tile.question.question_id, rateText, tile.status, comparing.value ? '并排看卷' : '查看本题答卷'].filter(Boolean).join('，')
}
function selectTile(tile: ReviewTile) {
  selectedQuestion.value = tile.question.question_id
  if (!comparing.value) openReview(scopeFor(tile), selectedQuestion.value)
}

const scoreDistribution = computed(() => {
  const bins = Array.from({ length: 10 }, () => 0)
  let complete = 0
  let pending = 0
  for (const student of examResults.value?.students ?? []) {
    if (!isCompleteStudent(student)) continue
    const ratio = studentRate(student)
    if (ratio === null) continue
    complete += 1
    if (student.needs_review_count > 0) pending += 1
    const index = Math.min(9, Math.max(0, Math.floor(ratio * 10 + 1e-9)))
    bins[index] = (bins[index] ?? 0) + 1
  }
  return {
    bins,
    complete,
    pending,
    incomplete: (examResults.value?.students.length ?? 0) - complete,
    max: Math.max(0, ...bins),
  }
})
const scoreDistributionLabel = computed(() => (
  `成绩分布：${scoreDistribution.value.bins
    .map((count, index) => `${index * 10}–${index * 10 + 10}% ${count} 人`)
    .join('，')}`
))
function retryResults(): void {
  if (props.sessionId > 0) void resultsStore.load(props.sessionId)
}

function openReview(scope: 'all' | 'teacher_pending' | SpotCheckScope, questionId: string | null, fromSummary = false): void {
  const history = router.options.history
  history.replace(history.location, {
    scanReviewSession: props.sessionId,
    scanReviewScrollTop: overview.value?.closest<HTMLElement>('.main-workspace')?.scrollTop ?? 0,
    scanReviewQuestion: fromSummary ? null : questionId,
    scanReviewSpotCheck: isSpotCheckScope(scope),
    scanReviewFilter: activeFilter.value,
    scanReviewComparing: comparing.value && !fromSummary,
  })
  const cancel = questionId ? openReviewEntry(props.sessionId, questionId) : undefined
  void router.push({
    path: '/grading',
    state: { fromScanReview: true },
    query: {
      session: String(props.sessionId),
      scope,
      entry: 'intervention',
      ...(questionId ? { question: questionId } : {}),
    },
  }).then(failure => { if (failure) cancel?.() }, () => cancel?.())
}
function openResults(): void {
  void router.push({
    path: '/results',
    query: { session: String(props.sessionId), tab: 'details' },
  })
}
function selectStage(id: ScanStageId): void {
  emit('select-stage', id)
}
</script>

<template>
  <section ref="overview" class="scan-stage" aria-label="复核总览">
    <StatePanel v-if="state === 'loading'" kind="loading" title="正在读取复核摘要…" />
    <StatePanel v-else-if="state === 'error'" kind="error" title="复核摘要暂时无法读取">
      <template #actions>
        <AppButton @click="emit('retry')">重新读取</AppButton>
        <AppButton @click="openReview('all', null)">打开复核队列</AppButton>
      </template>
    </StatePanel>
    <template v-else-if="state === 'ready' && summary.total > 0">
      <div class="review-status" data-review-status>
        <span class="review-status__icon" :class="{ 'is-pending': interventionPending }" aria-hidden="true">
          <CircleAlert v-if="interventionPending" /><Check v-else />
        </span>
        <div class="review-status__main">
          <h2
            class="review-status__headline"
            :class="{ 'is-pending': interventionPending > 0 }"
            tabindex="-1"
          >{{ interventionPending > 0 ? `还有 ${interventionPending} 项需要老师处理` : '本场评分已全部就绪' }}</h2>
          <p class="review-status__sub">
            <template v-if="interventionPending > 0">
              <span v-if="summary.ungraded"><i class="review-dot is-ungraded" aria-hidden="true" />未评分 {{ summary.ungraded }}</span>
              <span v-if="summary.failed"><i class="review-dot is-failed" aria-hidden="true" />处理失败 {{ summary.failed }}</span>
              <span v-if="summary.review"><i class="review-dot is-review" aria-hidden="true" />AI 待复核 {{ summary.review }}</span>
            </template>
            <template v-else>
              <span v-if="summary.teacher"><i class="review-dot is-teacher" aria-hidden="true" />教师已确认 {{ summary.teacher }} 项</span>
              <span v-if="summary.aiReady"><i class="review-dot is-ai" aria-hidden="true" />AI 已完成 {{ summary.aiReady }} 项</span>
            </template>
            <span>共 {{ summary.total }} 项评分</span>
          </p>
        </div>
        <FeedbackBanner v-if="examResults && resultsStore.state === 'stale-error'" tone="warning"
          description="成绩刷新失败，得分率和分布仍为上一次的结果。" action-label="重试" @action="retryResults" />
        <AppButton :variant="interventionPending ? 'secondary' : 'primary'" @click="openResults">查看成绩明细</AppButton>
        <AppButton v-if="interventionPending" variant="primary" data-pending-review
          @click="openReview('teacher_pending', firstPendingQuestionId, true)">
          去处理 {{ interventionPending }} 项 <ChevronRight :size="16" aria-hidden="true" />
        </AppButton>
      </div>
      <div class="review-main" :class="{ 'is-comparing': comparison }">
        <section class="review-rates" aria-label="各题得分率">
          <div class="review-rates__head">
            <h2>各题得分率</h2>
            <small v-if="visibleFilters.length < 2" class="review-rates__count">共 {{ questions.length }} 题</small>
            <div v-else class="app-segmented" role="group" aria-label="按题筛选">
              <button v-for="option in visibleFilters" :key="option.key" type="button" :aria-pressed="activeFilter === option.key"
                @click="filter = option.key">{{ option.label }} {{ option.count }} 题</button>
            </div>
            <AppButton size="small" :variant="comparing ? 'primary' : 'secondary'" :aria-pressed="comparing"
              @click="comparing = !comparing">
              <Columns2 :size="15" aria-hidden="true" />{{ comparing ? '返回总览' : '并排看卷' }}
            </AppButton>
          </div>
          <div v-for="group in reviewRateGroups" :key="group.label" class="review-rate-group">
            <h3>{{ group.label }}</h3>
            <div class="review-rate-grid">
              <button
                v-for="tile in group.tiles" :key="tile.question.question_id"
                type="button"
                class="review-rate-tile fx-lift"
                :class="{ 'has-pending': tile.pending > 0 && !tile.spot, 'has-spot': tile.spot }"
                :data-question-tile="tile.question.question_id"
                :title="tile.spot?.reason ?? (tile.question.teacher_confirmed_count ? '教师已确认 ' + tile.question.teacher_confirmed_count + ' 份' : undefined)"
                :aria-pressed="comparing ? comparison === tile : undefined"
                :aria-label="tileAriaLabel(tile)"
                @click="selectTile(tile)"
              >
                <strong class="review-rate-tile__question" :title="tile.question.question_id">{{ tile.question.question_id }}</strong>
                <span class="review-rate-tile__rate">
                  <i v-if="resultsLoading" class="review-skeleton" aria-hidden="true" />
                  <template v-else>
                    <strong>{{ tile.rate === null ? '—' : `${tile.rate}%` }}</strong>
                    <small
                      v-if="tile.rate !== null"
                      :title="`均分 ${formatScore(tile.average)}/${tile.question.max_score}`"
                    >{{ formatScore(tile.average) }} / {{ tile.question.max_score }} 分</small>
                  </template>
                </span>
                <span class="review-rate-tile__meter" aria-hidden="true">
                  <i v-if="tile.rate !== null" :style="{ width: tile.rate + '%' }" />
                </span>
                <small class="review-rate-tile__meta">{{ tile.status }}</small>
              </button>
            </div>
          </div>
          <p class="review-rates__hint">均分 / 满分　·　{{ comparing ? '点题卡切换对照' : '点题卡查看答卷，蓝条表示得分率' }}</p>
        </section>
        <ScanAnswerComparison v-if="comparison" :session-id="sessionId" :question-id="comparison.question.question_id"
          :scope="scopeFor(comparison)" :max-score="comparison.question.max_score"
          :reason="activeFilter === 'spot' ? comparison.spot?.reason : undefined"
          @open="openReview(scopeFor(comparison), comparison.question.question_id)" />
        <div v-else class="review-sidebar">
          <section v-if="pendingQuestions.length" class="review-pending" aria-label="待处理明细">
            <div class="review-rates__head">
              <h2>需要老师处理</h2><small>按题查看待处理答卷</small>
            </div>
            <div class="review-pending__list">
              <div class="review-pending__row" aria-hidden="true">
                <span>题号</span><span>未评分</span><span>失败</span><span>待复核</span><span>合计</span>
              </div>
              <button v-for="question in pendingQuestions" :key="question.question_id" type="button"
                class="review-pending__row"
                :aria-label="[question.question_id, '未评分 ' + (question.ungraded_count ?? 0),
                  '处理失败 ' + (question.failed_count ?? 0), 'AI 待复核 ' + question.needs_review_count, '看答卷'].join('，')"
                @click="openReview('teacher_pending', question.question_id)">
                <b>{{ question.question_id }}</b>
                <span>{{ question.ungraded_count || '—' }}</span>
                <span :class="{ 'is-failed': question.failed_count }">{{ question.failed_count || '—' }}</span>
                <span>{{ question.needs_review_count || '—' }}</span>
                <strong>{{ questionPending(question) }} 份 <ChevronRight :size="14" aria-hidden="true" /></strong>
              </button>
            </div>
          </section>
          <section v-if="spotChecks.length" class="review-spot-checks" aria-label="建议抽查">
            <div class="review-rates__head">
              <Search :size="16" aria-hidden="true" /><h2>建议抽查</h2>
              <small>可选，不计入待处理数</small>
            </div>
            <button v-for="row in spotChecks" :key="row.questionId" type="button"
              class="review-spot-check" :data-spot-check="row.questionId" @click="openReview(row.scope, row.questionId)">
              <strong>{{ row.questionId }}　{{ row.change.count }} 份改分</strong>
              <span class="review-spot-check__change">AI {{ row.change.from }} 分 → 教师 {{ row.change.to }} 分</span>
              <span class="review-spot-check__reason">另有 {{ row.sampleCount }} 份 AI 评为 {{ row.change.from }} 分，教师尚未确认</span>
              <span class="review-spot-check__action">抽查这 {{ row.sampleCount }} 份<ChevronRight aria-hidden="true" :size="14" /></span>
            </button>
          </section>
          <aside class="review-distribution" aria-label="成绩分布">
            <div class="review-rates__head">
              <h2>成绩分布</h2>
              <small v-if="resultsSummary?.average_sample_count">各题都有分数 {{ resultsSummary.average_sample_count }} 人</small>
            </div>
            <template v-if="resultsLoading">
              <i class="review-skeleton review-skeleton--line" aria-hidden="true" />
              <div class="review-distribution__chart is-skeleton" aria-hidden="true">
                <i v-for="index in 10" :key="index" class="review-skeleton" />
              </div>
            </template>
            <template v-else-if="resultsFailed">
              <StatePanel compact kind="error" title="成绩暂时无法读取" retry-label="重试" @retry="retryResults" />
            </template>
            <template v-else-if="resultsSummary">
              <dl v-if="resultsSummary.average_sample_count" class="review-distribution__summary">
                <div><dt>均分</dt><dd>{{ formatScore(resultsSummary.average_score) }}</dd></div>
                <div><dt>最高</dt><dd>{{ formatScore(resultsSummary.highest_score) }}</dd></div>
                <div><dt>最低</dt><dd>{{ formatScore(resultsSummary.lowest_score) }}</dd></div>
              </dl>
              <template v-if="scoreDistribution.complete">
              <div class="review-distribution__chart" role="img" :aria-label="scoreDistributionLabel">
                <i
                  v-for="(count, index) in scoreDistribution.bins" :key="index"
                  :data-score-bin="index"
                  :class="{ 'is-peak': count === scoreDistribution.max }"
                  :style="{ height: scoreDistribution.max > 0 ? `${(count / scoreDistribution.max) * 100}%` : '0%' }"
                  :title="`${index * 10}–${index * 10 + 10}%：${count} 人`"
                ><b v-if="count">{{ count }}</b></i>
              </div>
              <ol class="review-distribution__scale" aria-hidden="true">
                <li v-for="index in 11" :key="index">{{ (index - 1) * 10 }}%</li>
              </ol>
              <p class="review-distribution__note">总分得分率 · 柱顶为人数<template v-if="scoreDistribution.pending"> · 含 {{ scoreDistribution.pending }} 人待复核</template></p>
              </template>
              <p v-else class="review-distribution__note">暂无可统计的总分得分率。</p>
              <p v-if="scoreDistribution.incomplete" class="review-distribution__note">
                {{ scoreDistribution.incomplete }} 人评分不完整或满分无效，未计入柱图。
              </p>
            </template>
          </aside>
        </div>
      </div>
    </template>
    <StatePanel v-else-if="state === 'ready'" kind="empty" title="还没有评分结果">
      <template #actions><AppButton variant="secondary" @click="selectStage('grade')">去批改</AppButton></template>
    </StatePanel>
    <StatePanel v-else kind="empty" title="完成扫描预检后，这里会建立本场考试的复核队列。" />
  </section>
</template>
