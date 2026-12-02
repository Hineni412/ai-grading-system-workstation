<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { examPickerKey } from '../composables/useSessionSwitch'
import { useRoute, useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import { Play } from '@lucide/vue'

import { ApiError } from '../api/errors'
import {
  confirmReviewItems,
  type ReviewConfirmInput,
  type ReviewItemLike,
} from '../api/review'
import { fetchScoreImportState } from '../api/score-import'
import AppButton from '../components/design-system/AppButton.vue'
import BackButton from '../components/design-system/BackButton.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import ReviewBatchWorkspace from '../components/review/ReviewBatchWorkspace.vue'
import ImportDiagnosisWorkspace from '../components/review/ImportDiagnosisWorkspace.vue'
import ReviewDeepWorkspace from '../components/review/ReviewDeepWorkspace.vue'
import ReviewFeedbackToast from '../components/review/ReviewFeedbackToast.vue'
import ReviewStudentStrip from '../components/review/ReviewStudentStrip.vue'
import { invalidateSessionResults } from '../components/results-center/session-results-cache'
import { useReviewKeyboard } from '../components/review/useReviewKeyboard'
import { useReviewStudentNav } from '../components/review/useReviewStudentNav'
import '../styles/review-queue.css'
import '../styles/review-evidence.css'
import '../styles/review-scoring.css'
import { useReviewDraftStore, type ReviewTarget } from '../stores/review-drafts'
import {
  useReviewQueueStore,
  type ReviewSort,
} from '../stores/review-queue'
import { useSessionStore } from '../stores/session'
import { useResultsCenterStore } from '../stores/results-center'

const route = useRoute()
const router = useRouter()
const sessionStore = useSessionStore()
const reviewStore = useReviewQueueStore()
const draftStore = useReviewDraftStore()
const resultsStore = useResultsCenterStore()
const reviewPage = ref<HTMLElement | null>(null)
const batchSubmitting = ref(false)
const feedback = ref('')
const feedbackTone = ref<'success' | 'warning' | 'error'>('success')
const deepSaveRefresh = ref<{ target: ReviewTarget; state: 'loading' | 'failed' } | null>(null)
let deepSelectionVersion = 0
const { mode, deepSwitching } = storeToRefs(reviewStore)
const { selectQuestionFromRoute: selectQuestion, updateScope, refreshServerState, openStudentQuestion, syncValidatedQuery } = reviewStore
const batchScrollTop = ref(0)
const ANSWER_PANEL_STORAGE_KEY = 'ai-grading:review-answer-panel:v1'
const answerPanelOpen = ref(false)

let unmounting = false

const studentNavContext = useReviewStudentNav({ mode, openStudentQuestion })
const {
  deepItem,
  previousDeepItem,
  nextDeepItem,
  studentNav,
  activeStudentId,
  stripStudent,
  studentStripEntries,
  showStudentStrip,
  studentSearchOptions,
  studentSearchNotice,
  openStudentPick,
  openQuestionNav,
  openStudentNav,
} = studentNavContext

watch([
  () => sessionStore.selectedSessionId, () => reviewStore.contextGeneration,
  () => reviewStore.selectedQuestionId, () => reviewStore.selectedReviewItemId, mode,
], () => {
  deepSelectionVersion += 1
  deepSaveRefresh.value = null
}, { flush: 'sync' })

const { onKeydown, focusBatchScore } = useReviewKeyboard({
  mode,
  reviewPage,
  onQuestionNav: openQuestionNav,
  onStudentNav: openStudentNav,
})

const resultsReturnView = computed(() => {
  const saved = resultsStore.viewState
  return saved?.sessionId === sessionStore.selectedSessionId ? saved : null
})
const resultsReturnPath = computed(() => {
  if (route.query.entry !== 'results') return null
  if (resultsReturnView.value) return resultsReturnView.value.fullPath
  return router.resolve({
    path: '/results',
    query: { tab: 'details', ...(sessionStore.selectedSessionId === null ? {} : { session: String(sessionStore.selectedSessionId) }) },
  }).fullPath
})
const resultsReturnLabel = computed(() => resultsReturnPath.value ? resultsReturnView.value?.tabLabel ?? '成绩明细' : '')

const isImportSession = ref(false)
watch(() => sessionStore.selectedSessionId, async (sessionId) => {
  isImportSession.value = false
  if (sessionId === null) return
  const kind = sessionStore.currentSession?.kind
  if (kind) {
    isImportSession.value = kind === 'zhixue_import'
    return
  }
  try {
    const state = await fetchScoreImportState(sessionId)
    if (sessionStore.selectedSessionId === sessionId) {
      isImportSession.value = state.kind === 'zhixue_import'
    }
  } catch { /* kind probe failed: keep the normal queue flow */ }
}, { immediate: true })

const overviewReturnPath = computed(() => {
  const sessionId = sessionStore.selectedSessionId
  if (route.query.entry !== 'intervention' || sessionId === null || isImportSession.value) return null
  return router.resolve({ name: 'grading-run', params: { sessionId } }).path
})

async function returnToResults(): Promise<void> {
  const target = resultsReturnPath.value
  if (!target) return
  // 先结束当前页排队中的路由同步，避免离开后又写回复核页面的查询条件。
  await reviewStore.waitForRouteSync()
  if (router.options.history.state.back === target) router.back()
  else await router.replace(target)
}

async function returnToOverview(): Promise<void> {
  const path = overviewReturnPath.value
  if (!path) return
  await reviewStore.waitForRouteSync()
  const { back, fromScanReview } = router.options.history.state
  if (fromScanReview === true && typeof back === 'string' && router.resolve(back).path === path) router.back()
  else await router.replace({ path, query: { stage: 'review' } })
}

const hasRetainedContentError = computed(() =>
  Boolean(
    reviewStore.errorMessage
    && (
      (reviewStore.questionLoadState === 'error' && reviewStore.questions.length > 0)
      || (reviewStore.itemLoadState === 'error' && reviewStore.items.length > 0)
    ),
  ),
)
const initialLoading = computed(() =>
  reviewStore.questionLoadState === 'loading' && reviewStore.questions.length === 0,
)
const firstLoadError = computed(() =>
  Boolean(
    reviewStore.errorMessage
    && !hasRetainedContentError.value
    && (
      (reviewStore.questionLoadState === 'error' && reviewStore.questions.length === 0)
      || (reviewStore.itemLoadState === 'error' && reviewStore.items.length === 0)
    ),
  ),
)
const noQuestions = computed(() =>
  reviewStore.questionLoadState === 'ready' && reviewStore.questions.length === 0,
)
const hasValidatedQuestion = computed(() =>
  reviewStore.selectedQuestionId !== null
  && reviewStore.questions.some(
    (question) => question.question_id === reviewStore.selectedQuestionId,
  ),
)
const selectedQuestionIdForView = computed(() => reviewStore.selectedQuestionId ?? '')

function openGradingRun(): void {
  const sessionId = sessionStore.selectedSessionId
  if (sessionId !== null) void router.push(`/sessions/${sessionId}/grading-run`)
}

async function retry(): Promise<void> {
  if (deepSaveRefresh.value !== null) {
    const { target, state } = deepSaveRefresh.value
    if (state === 'failed') await refreshDeepSave(target)
    return
  }
  const sessionId = sessionStore.selectedSessionId
  if (sessionId === null) return
  await refreshServerState(sessionId, reviewStore.selectedQuestionId ?? '', reviewStore.selectedReviewItemId)
}

async function confirmBatch(
  inputs: ReviewConfirmInput[],
  draftKeys: string[],
  submittedItems: ReviewItemLike[],
): Promise<void> {
  if (
    batchSubmitting.value
    || inputs.length === 0
    || submittedItems.length !== inputs.length
  ) return
  const sessionId = submittedItems[0]?.session_id
  const questionId = submittedItems[0]?.question_id
  if (!sessionId || !questionId) return
  const submittedContextGeneration = reviewStore.contextGeneration

  batchSubmitting.value = true
  feedback.value = ''
  try {
    await confirmReviewItems(sessionId, questionId, inputs)
    invalidateSessionResults(sessionId)
    draftStore.markConfirmedMany(draftKeys)

    const stillOnSubmittedContext =
      !unmounting
      && reviewStore.contextGeneration === submittedContextGeneration
      && sessionStore.selectedSessionId === sessionId
      && reviewStore.selectedQuestionId === questionId
    if (stillOnSubmittedContext) {
      await refreshServerState(sessionId, questionId, null)
    }

    const refreshFailed = stillOnSubmittedContext
      && (
        reviewStore.questionLoadState === 'error'
        || reviewStore.itemLoadState === 'error'
      )
    feedbackTone.value = refreshFailed ? 'warning' : 'success'
    feedback.value = refreshFailed
      ? `本批 ${inputs.length} 份评分已保存，但页面刷新失败；可安全重新加载。`
      : `本批 ${inputs.length} 份评分已确认。`
  } catch (error) {
    feedbackTone.value = 'error'
    feedback.value = error instanceof ApiError && error.kind === 'conflict'
      ? '本批中有答卷已被更新，整批草稿仍保留。请重新加载后核对再确认。'
      : '确认失败，整批草稿已保留。请检查网络后重试。'
  } finally {
    batchSubmitting.value = false
  }
}

async function openItem(reviewItemId: string): Promise<void> {
  const scrollingElement = reviewPage.value?.parentElement
  batchScrollTop.value = scrollingElement?.scrollTop ?? 0
  reviewStore.selectItem(reviewItemId)
  mode.value = 'deep'
  syncValidatedQuery()
  await reviewStore.waitForRouteSync()
}

async function closeDeepReview(): Promise<void> {
  if (resultsReturnPath.value) {
    await returnToResults()
    return
  }
  mode.value = 'batch'
  syncValidatedQuery()
  await reviewStore.waitForRouteSync()
  await nextTick()
  const scrollingElement = reviewPage.value?.parentElement
  if (scrollingElement) scrollingElement.scrollTop = batchScrollTop.value
}

function handleDeepConfirmed(target: ReviewTarget, isCurrent: () => boolean): void {
  if (isCurrent()) void refreshDeepSave(target)
}

async function refreshDeepSave(target: ReviewTarget): Promise<void> {
  const version = deepSelectionVersion
  const stillViewing = () => !unmounting && version === deepSelectionVersion && mode.value === 'deep'
    && sessionStore.selectedSessionId === target.sessionId && reviewStore.selectedQuestionId === target.questionId
    && reviewStore.selectedReviewItemId === target.reviewItemId
  if (!stillViewing()) return
  feedback.value = ''
  deepSaveRefresh.value = { target, state: 'loading' }
  let returnToBatch = false
  const refreshed = await reviewStore.refreshConfirmedScore(target.sessionId, target.questionId, () => {
    if (!stillViewing()) return false
    deepSaveRefresh.value = null
    feedbackTone.value = 'success'
    feedback.value = '此份评分已保存。'
    returnToBatch = !resultsReturnPath.value
    if (returnToBatch) mode.value = 'batch'
    return true
  })
  if (!refreshed) {
    if (stillViewing()) deepSaveRefresh.value = { target, state: 'failed' }
    return
  }
  // 成绩明细入口确认后留在深查页继续复核；其他入口维持返回行为。
  if (returnToBatch && !unmounting && mode.value === 'batch'
    && sessionStore.selectedSessionId === target.sessionId && reviewStore.selectedQuestionId === target.questionId) {
    await closeDeepReview()
    return
  }
  await nextTick()
  if (stillViewing()) {
    reviewPage.value
      ?.querySelector<HTMLInputElement>('.review-quick-score input')
      ?.focus()
  }
}

const stopRouteSync = reviewStore.connectRoute(router, sessionStore, activeStudentId)

// 从成绩页进入且带学生参数时，复用有效的成绩快照生成该生各题横条。
const stopStudentStripWatch = watch(
  [activeStudentId, () => sessionStore.selectedSessionId],
  ([studentId, sessionId]) => {
    if (studentId === null || sessionId === null) return
    void resultsStore.ensure(sessionId)
  },
  { immediate: true },
)

const stopAnswerPanelWatch = watch(
  answerPanelOpen,
  (open) => {
    try {
      localStorage.setItem(ANSWER_PANEL_STORAGE_KEY, open ? '1' : '0')
    } catch {
      // 隐私模式等场景下写入失败时仅本次会话生效
    }
  },
)

onMounted(() => {
  answerPanelOpen.value = localStorage.getItem(ANSWER_PANEL_STORAGE_KEY) === '1'
  window.addEventListener('keydown', onKeydown)
})

onBeforeUnmount(() => {
  unmounting = true
  stopRouteSync()
  stopStudentStripWatch()
  stopAnswerPanelWatch()
  window.removeEventListener('keydown', onKeydown)
})
const examPicker = inject(examPickerKey, ref(false))
</script>

<template>
  <section
    ref="reviewPage"
    class="review-page"
    :class="{ 'review-page--deep': mode === 'deep' }"
    aria-labelledby="review-page-title"
  >
    <PageHeader
      :title="resultsReturnPath ? '学生作答' : '复核'"
      title-id="review-page-title"
    >
      <template #back>
        <BackButton
          v-if="resultsReturnPath && !deepItem"
          :label="resultsReturnLabel"
          @click="returnToResults"
        />
        <BackButton
          v-else-if="overviewReturnPath && !deepItem"
          label="复核总览"
          @click="returnToOverview"
        />
      </template>
      <template #actions>
        <AppButton
          v-if="!resultsReturnPath && !overviewReturnPath && !isImportSession"
          class="review-page__run-switch"
          :disabled="sessionStore.selectedSessionId === null"
          :title="sessionStore.selectedSessionId === null ? '请先选择考试' : '返回当前考试的考试批改'"
          @click="openGradingRun"
        >
          <template #leading><Play :size="15" :stroke-width="2" aria-hidden="true" /></template>
          考试批改
        </AppButton>
      </template>
    </PageHeader>


    <FeedbackBanner
      v-if="deepSaveRefresh?.state === 'failed' || hasRetainedContentError"
      tone="warning"
      :title="deepSaveRefresh?.state === 'failed' ? '此份评分已保存。页面暂时无法刷新。' : '评分内容刷新失败'"
      :description="reviewStore.errorMessage"
      action-label="重新加载"
      @action="retry"
    />

    <StatePanel v-if="sessionStore.selectedSessionId === null && sessionStore.loadState === 'loading'" kind="loading" title="正在读取考试列表" />
    <StatePanel v-else-if="sessionStore.selectedSessionId === null && sessionStore.loadState === 'error'" kind="error"
      title="考试列表暂时无法读取" retry-label="重新加载" @retry="sessionStore.initialize()" />
    <StatePanel
      v-else-if="sessionStore.selectedSessionId === null"
      kind="empty"
      title="请先选择考试"
      description="选择后可继续核对这场考试的作答与评分。"
    ><template #actions><AppButton @click="examPicker = true">选择考试</AppButton></template></StatePanel>
    <ImportDiagnosisWorkspace v-else-if="isImportSession" :key="sessionStore.selectedSessionId" :session-id="sessionStore.selectedSessionId" />
    <StatePanel
      v-else-if="initialLoading"
      kind="loading"
      title="正在读取复核队列"
      description="正在核对每道题的未评分、AI 结果和教师确认状态。"
    />
    <StatePanel
      v-else-if="firstLoadError"
      kind="error"
      title="评分内容加载失败"
      :description="reviewStore.errorMessage"
      retry-label="重新加载"
      @retry="retry"
    />
    <StatePanel
      v-else-if="noQuestions"
      kind="empty"
      title="当前考试还没有可干预的评分题目"
    />

    <ReviewDeepWorkspace
      v-else-if="hasValidatedQuestion && deepItem"
      :item="deepItem"
      :previous-item="previousDeepItem"
      :next-item="nextDeepItem"
      :back-label="resultsReturnLabel"
      :session-id="sessionStore.selectedSessionId"
      :question-id="reviewStore.selectedQuestionId"
      :student-nav="studentNav"
      :student-options="studentSearchOptions"
      :active-student-id="activeStudentId"
      :student-search-notice="studentSearchNotice"
      :answer-panel-open="answerPanelOpen"
      :switching="deepSwitching"
      :stay-after-confirm="resultsReturnPath !== null"
      :refreshing-saved-score="deepSaveRefresh !== null"
      @back="closeDeepReview"
      @student-nav="openStudentNav"
      @student-pick="openStudentPick"
      @toggle-answer-panel="answerPanelOpen = !answerPanelOpen"
      @confirmed="handleDeepConfirmed"
    >
      <template #strip>
        <Transition name="fx-disclosure">
          <ReviewStudentStrip
            v-if="showStudentStrip"
            :entries="studentStripEntries"
            :selected-question-id="reviewStore.selectedQuestionId"
            :switching="deepSwitching"
            :student-name="stripStudent!.student_name"
            @question-nav="openQuestionNav"
            @open-question="openStudentQuestion"
          />
        </Transition>
      </template>
    </ReviewDeepWorkspace>

    <ReviewBatchWorkspace
      v-else-if="hasValidatedQuestion"
      :questions="reviewStore.questions"
      :selected-question-id="selectedQuestionIdForView"
      :items="reviewStore.pageItems"
      :queue-items="reviewStore.filteredItems"
      :search="reviewStore.search"
      :search-students="reviewStore.searchStudents"
      :scope="reviewStore.scope"
      :sort="reviewStore.sort"
      :page="reviewStore.page"
      :total-pages="reviewStore.totalPages"
      :filtered-total="reviewStore.filteredItems.length"
      :loading="reviewStore.itemLoadState === 'loading'"
      :submitting="batchSubmitting"
      :answer-panel-open="answerPanelOpen"
      @toggle-answer-panel="answerPanelOpen = !answerPanelOpen"
      @select-question="selectQuestion"
      @update-search="reviewStore.setSearch"
      @update-scope="updateScope"
      @update-sort="(value: ReviewSort) => reviewStore.setSort(value)"
      @update-page="reviewStore.setPage"
      @open-item="openItem"
      @focus-score="focusBatchScore"
      @confirm-batch="confirmBatch"
    />

    <ReviewFeedbackToast
      :message="feedback"
      :tone="feedbackTone"
      @dismiss="feedback = ''"
    />
  </section>
</template>

<style scoped>
.import-link { font-weight: var(--font-weight-semibold); }
</style>
