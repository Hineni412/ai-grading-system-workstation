<script setup lang="ts">
import { computed, useTemplateRef, watchEffect } from 'vue'
import { useRouter } from 'vue-router'
import { ChevronRight } from '@lucide/vue'

import type { ResultsCenterQuestion } from '../../api/results-center'
import type { ReviewQuestionSummary } from '../../api/review'
import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { useResultsCenterStore } from '../../stores/results-center'
import { isSpotCheckScope, reviewSpotChecks, type SpotCheckScope } from '../review/spot-check'
import type { InterventionState, InterventionSummary, ReviewOverviewPosition, ScanStageId } from './scan-stage'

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
const resultsStore = useResultsCenterStore()
const overview = useTemplateRef<HTMLElement>('overview')

const interventionPending = computed(() => (
  props.summary.ungraded + props.summary.failed + props.summary.review
))

function questionPending(question: ReviewQuestionSummary): number {
  return (question.ungraded_count ?? 0) + (question.failed_count ?? 0) + question.needs_review_count
}
const firstPendingQuestionId = computed(() => (
  props.questions.find((question) => questionPending(question) > 0)?.question_id ?? null
))

const OBJECTIVE_QUESTION_TYPES = new Set(['choice', 'single_choice', 'multi_choice', 'fill_blank'])
const examResults = computed(() => resultsStore.results?.session_id === props.sessionId ? resultsStore.results : null)
const resultsQuestions = computed(() => new Map<string, ResultsCenterQuestion>(
  (examResults.value?.questions ?? []).map((question) => [question.question_id, question]),
))
const resultsSummary = computed(() => examResults.value?.summary ?? null)
const spotChecks = computed(() => {
  const results = resultsStore.results
  return results?.session_id === props.sessionId ? reviewSpotChecks(props.questions, results.students) : []
})
const resultsLoading = computed(() => !examResults.value
  && (resultsStore.state === 'idle' || resultsStore.state === 'loading'))
const resultsFailed = computed(() => !examResults.value
  && (resultsStore.state === 'error' || resultsStore.state === 'stale-error'))

watchEffect(() => {
  const element = overview.value
  const position = props.returnPosition
  if (!element || !position || props.state !== 'ready' || resultsLoading.value) return
  const entry = position.questionId === null
    ? '[data-pending-review]'
    : `[data-question-tile="${CSS.escape(position.questionId)}"]`
  const spotCheck = position.spotCheck && position.questionId !== null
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
  return {
    question,
    pending,
    status: pending > 0 ? `待处理 ${pending} 份` : confirmed > 0 ? `教师已确认 ${confirmed} 份` : '',
    rate,
    average: results?.average_score ?? null,
  }
}
const reviewRateGroups = computed(() => [
  {
    label: '客观题',
    tiles: props.questions
      .filter((question) => OBJECTIVE_QUESTION_TYPES.has(question.question_type ?? ''))
      .map(reviewTile),
  },
  {
    label: '解答题',
    tiles: props.questions
      .filter((question) => !OBJECTIVE_QUESTION_TYPES.has(question.question_type ?? ''))
      .map(reviewTile),
  },
].filter((group) => group.tiles.length))
function tileAriaLabel(tile: ReviewTile): string {
  const rateText = tile.rate === null ? '暂无得分率' : `得分率 ${tile.rate}%`
  return [tile.question.question_id, rateText, tile.status, '查看本题答卷'].filter(Boolean).join('，')
}
function tileRateColor(rate: number | null): string | undefined {
  if (rate === null) return undefined
  if (rate <= 50) return `color-mix(in srgb, var(--review-rate-low), var(--review-rate-mid) ${rate * 2}%)`
  return `color-mix(in srgb, var(--review-rate-mid), var(--review-rate-high) ${(rate - 50) * 2}%)`
}
const reviewStatusSegments = computed(() => [
  { label: '教师已确认', count: props.summary.teacher, color: 'var(--color-accent)' },
  { label: 'AI 已完成', count: props.summary.aiReady, color: 'var(--chart-2)' },
  { label: 'AI 待复核', count: props.summary.review, color: 'var(--color-warning)' },
  { label: '处理失败', count: props.summary.failed, color: 'var(--color-danger)' },
  { label: '未评分', count: props.summary.ungraded, color: 'var(--color-border-strong)' },
].filter((segment) => segment.count > 0)
  .map((segment) => ({
    ...segment,
    percent: props.summary.total > 0
      ? (segment.count / props.summary.total) * 100
      : 0,
  })))

const scoreDistribution = computed(() => {
  const bins = Array.from({ length: 10 }, () => 0)
  let complete = 0
  for (const student of examResults.value?.students ?? []) {
    if (student.status !== 'complete') continue
    complete += 1
    const ratio = student.max_score > 0 ? student.current_score / student.max_score : 0
    const index = Math.min(9, Math.max(0, Math.floor(ratio * 10)))
    bins[index] = (bins[index] ?? 0) + 1
  }
  return {
    bins,
    complete,
    incomplete: (examResults.value?.students.length ?? 0) - complete,
    max: Math.max(0, ...bins),
  }
})
const scoreDistributionLabel = computed(() => (
  `成绩分布：${scoreDistribution.value.bins
    .map((count, index) => `${index * 10}–${index * 10 + 10}% ${count} 人`)
    .join('，')}`
))
function formatScore(value: number | null): string {
  return value === null ? '—' : String(Math.round(value * 10) / 10)
}
function retryResults(): void {
  if (props.sessionId > 0) void resultsStore.load(props.sessionId)
}

function openReview(scope: 'all' | 'teacher_pending' | SpotCheckScope, questionId: string | null): void {
  const history = router.options.history
  // 位置存在总览的历史条目上，浏览器后退也能恢复。
  history.replace(history.location, {
    scanReviewSession: props.sessionId,
    scanReviewScrollTop: overview.value?.closest('.main-workspace')?.scrollTop ?? 0,
    scanReviewQuestion: scope === 'teacher_pending' ? null : questionId,
    scanReviewSpotCheck: isSpotCheckScope(scope),
  })
  void router.push({
    path: '/grading',
    state: { fromScanReview: true },
    query: {
      session: String(props.sessionId),
      scope,
      entry: 'intervention',
      ...(questionId ? { question: questionId } : {}),
    },
  })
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
          <div class="review-status__bar" role="img" :aria-label="reviewStatusSegments.map((segment) => `${segment.label} ${segment.count} 项`).join('，')">
            <i
              v-for="segment in reviewStatusSegments" :key="segment.label"
              :style="{ width: `${segment.percent}%`, background: segment.color }"
              :title="`${segment.label} ${segment.count} 项`"
            />
          </div>
        </div>
        <AppButton
          v-if="interventionPending > 0" variant="primary" data-pending-review
          @click="openReview('teacher_pending', firstPendingQuestionId)"
        >处理待复核 {{ interventionPending }} 项</AppButton>
        <AppButton v-else variant="primary" @click="openResults">查看成绩明细</AppButton>
      </div>
      <FeedbackBanner v-if="examResults && resultsStore.state === 'stale-error'" tone="warning"
        description="成绩刷新失败，得分率和分布仍为上一次的结果。" action-label="重试" @action="retryResults" />
      <div class="review-main">
        <section class="review-rates" aria-label="各题得分率">
          <div class="review-rates__head">
            <h2>各题得分率</h2>
            <span class="review-rates__hint">均分 / 满分 · 选题查看答卷</span>
            <div class="review-rate-legend" role="img" aria-label="得分率颜色从 0% 的红色，经 50% 的黄色，到 100% 的绿色">
              <span>0%</span><span class="review-rate-legend__scale" /><span>100%</span>
            </div>
          </div>
          <div v-for="group in reviewRateGroups" :key="group.label" class="review-rate-group">
            <h3>{{ group.label }}</h3>
            <div class="review-rate-grid">
              <button
                v-for="tile in group.tiles" :key="tile.question.question_id"
                type="button"
                class="review-rate-tile fx-lift"
                :class="{ 'has-pending': tile.pending > 0 }"
                :style="{ backgroundColor: tileRateColor(tile.rate) }"
                :data-question-tile="tile.question.question_id"
                :aria-label="tileAriaLabel(tile)"
                @click="openReview('all', tile.question.question_id)"
              >
                <strong class="review-rate-tile__question" :title="tile.question.question_id">{{ tile.question.question_id }}</strong>
                <span class="review-rate-tile__rate">
                  <i v-if="resultsLoading" class="review-skeleton" aria-hidden="true" />
                  <template v-else>
                    <strong>{{ tile.rate === null ? '—' : `${tile.rate}%` }}</strong>
                    <small
                      v-if="tile.rate !== null"
                      :title="`均分 ${formatScore(tile.average)}/${tile.question.max_score}`"
                    >{{ formatScore(tile.average) }}/{{ tile.question.max_score }}</small>
                  </template>
                </span>
                <small v-if="tile.status" class="review-rate-tile__meta">{{ tile.status }}</small>
              </button>
            </div>
          </div>
        </section>
        <div class="review-sidebar">
          <aside class="review-distribution" aria-label="成绩分布">
            <div class="review-rates__head">
              <h2>成绩分布</h2><span class="review-rates__hint">按总分得分率统计人数</span>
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
              <p v-if="resultsSummary.average_sample_count" class="review-distribution__summary">
                各题都有分数 {{ resultsSummary.average_sample_count }} 人 · 均分 {{ formatScore(resultsSummary.average_score) }} · 最高 {{ formatScore(resultsSummary.highest_score) }} · 最低 {{ formatScore(resultsSummary.lowest_score) }}
              </p>
              <template v-if="scoreDistribution.complete">
              <div class="review-distribution__chart" role="img" :aria-label="scoreDistributionLabel">
                <i
                  v-for="(count, index) in scoreDistribution.bins" :key="index"
                  :data-score-bin="index"
                  :style="{ height: scoreDistribution.max > 0 ? `${(count / scoreDistribution.max) * 100}%` : '0%' }"
                  :title="`${index * 10}–${index * 10 + 10}%：${count} 人`"
                ><b v-if="count">{{ count }}</b></i>
              </div>
              <ol class="review-distribution__scale" aria-hidden="true">
                <li v-for="index in 11" :key="index">{{ (index - 1) * 10 }}%</li>
              </ol>
              </template>
              <p v-else class="review-distribution__note">还没有完成全部评分的学生。</p>
              <p v-if="scoreDistribution.incomplete" class="review-distribution__note">
                {{ scoreDistribution.incomplete }} 人仍有待处理评分项，未计入柱图。
              </p>
              <AppButton v-if="interventionPending" variant="ghost" @click="openResults">在成绩中心查看明细</AppButton>
            </template>
          </aside>
          <section v-if="spotChecks.length" class="review-spot-checks" aria-label="建议抽查">
            <div class="review-rates__head"><h2>建议抽查</h2></div>
            <button v-for="row in spotChecks" :key="row.questionId" type="button"
              class="review-spot-check" :data-spot-check="row.questionId" @click="openReview(row.scope, row.questionId)">
              <strong>{{ row.questionId }}</strong>
              <span class="review-spot-check__action">看答卷<ChevronRight aria-hidden="true" :size="14" /></span>
              <span class="review-spot-check__reason">{{ row.reason }}</span>
            </button>
          </section>
        </div>
      </div>
    </template>
    <StatePanel v-else-if="state === 'ready'" kind="empty" title="还没有评分结果">
      <template #actions><AppButton variant="secondary" @click="selectStage('grade')">去批改</AppButton></template>
    </StatePanel>
    <StatePanel v-else kind="empty" title="完成扫描预检后，这里会建立本场考试的复核队列。" />
  </section>
</template>
