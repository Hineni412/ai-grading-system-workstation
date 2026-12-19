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
import ReviewAnswerPanel from '../components/review/ReviewAnswerPanel.vue'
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
const batchRefreshRequired = ref(false)
const batchConflict = ref(false)
const feedback = ref('')
const feedbackTone = ref<'success' | 'warning' | 'error'>('success')
const deepSaveRefresh = ref<{ target: ReviewTarget; state: 'loading' | 'failed' } | null>(null)
let deepSelectionVersion = 0
const { mode, deepSwitching } = storeToRefs(reviewStore)
const { selectQuestionFromRoute: selectQuestion, updateScope, refreshServerState, openStudentQuestion, syncValidatedQuery } = reviewStore
let batchPosition: { scrollTop: number; stripLeft: number; question: string | null; item: string } | null = null
// 深查返回时先用已知比例占位，避免图片加载前滚动位置被截断。
const batchImageAspects = ref<Record<string, number>>({})
watch([() => sessionStore.selectedSessionId, () => reviewStore.selectedQuestionId], () => {
  batchImageAspects.value = {}
  batchPosition = null
  batchRefreshRequired.value = false
  batchConflict.value = false
  feedback.value = ''
})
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
const fromWorkbench = router.options.history.state.back === '/workbench'
const resultsReturnPath = computed(() => {
  if (route.query.entry !== 'results') return null
  if (fromWorkbench) return '/workbench'
  if (resultsReturnView.value) return resultsReturnView.value.fullPath
  return router.resolve({
    path: '/results',
    query: { tab: 'details', ...(sessionStore.selectedSessionId === null ? {} : { session: String(sessionStore.selectedSessionId) }) },
  }).fullPath
})
const resultsReturnLabel = computed(() => resultsReturnPath.value ? fromWorkbench ? '工作台' : resultsReturnView.value?.tabLabel ?? '成绩明细' : '')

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
  const questionId = reviewStore.selectedQuestionId
  batchConflict.value = false
  feedback.value = ''
  await refreshServerState(sessionId, questionId ?? '', mode.value === 'deep' ? reviewStore.selectedReviewItemId : null)
  if (sessionId === sessionStore.selectedSessionId && questionId === reviewStore.selectedQuestionId
    && reviewStore.itemLoadState === 'ready') batchRefreshRequired.value = false
}

async function confirmBatch(
  inputs: ReviewConfirmInput[],
  draftKeys: string[],
  submittedItems: ReviewItemLike[],
): Promise<void> {
  if (
    batchSubmitting.value
    || batchRefreshRequired.value
    || inputs.length === 0
    || submittedItems.length !== inputs.length
  ) return
  const sessionId = submittedItems[0]?.session_id
  const questionId = submittedItems[0]?.question_id
  if (!sessionId || !questionId) return
  const submittedContextGeneration = reviewStore.contextGeneration
  const stillCurrent = () => !unmounting && mode.value === 'batch'
    && reviewStore.contextGeneration === submittedContextGeneration
    && sessionStore.selectedSessionId === sessionId && reviewStore.selectedQuestionId === questionId

  batchSubmitting.value = true
  batchConflict.value = false
  feedback.value = ''
  try {
    await confirmReviewItems(sessionId, questionId, inputs)
    invalidateSessionResults(sessionId)
    draftStore.markConfirmedMany(draftKeys)

    if (!stillCurrent()) return
    await refreshServerState(sessionId, questionId, null)
    if (!stillCurrent()) return
    batchRefreshRequired.value = reviewStore.itemLoadState === 'error'
    if (!batchRefreshRequired.value) {
      feedbackTone.value = 'success'
      feedback.value = `${questionId} 的 ${inputs.length} 份评分已确认。`
    }
  } catch (error) {
    if (!stillCurrent()) return
    feedbackTone.value = 'error'
    batchConflict.value = error instanceof ApiError && error.kind === 'conflict'
    feedback.value = batchConflict.value
      ? '本批中有答卷已被更新，整批草稿仍保留。请重新加载后核对再确认。'
      : '确认失败，整批草稿已保留。请检查网络后重试。'
  } finally {
    batchSubmitting.value = false
  }
}

async function openItem(reviewItemId: string): Promise<void> {
  batchPosition = {
    scrollTop: reviewPage.value?.querySelector('.review-batch-body')?.scrollTop ?? 0,
    stripLeft: reviewPage.value?.querySelector('.review-question-strip')?.scrollLeft ?? 0,
    question: reviewStore.selectedQuestionId,
    item: reviewItemId,
  }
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
  const batch = reviewPage.value?.querySelector<HTMLElement>('.review-batch-workspace')
  if (!batch) return
  const position = batchPosition
  batchPosition = null
  const sameQuestion = position?.question === reviewStore.selectedQuestionId
  const strip = batch.querySelector('.review-question-strip')
  const body = batch.querySelector('.review-batch-body')
  if (position && sameQuestion) {
    if (strip) strip.scrollLeft = position.stripLeft
    if (body) body.scrollTop = position.scrollTop
  }
  const targetId = reviewStore.selectedReviewItemId ?? position?.item
  const entry = targetId && batch.querySelector<HTMLElement>(`[data-review-item-id="${CSS.escape(targetId)}"] .review-answer-sheet__deep`)
  if (entry) {
    entry.focus({ preventScroll: true })
    if (!sameQuestion || targetId !== position?.item) entry.scrollIntoView({ block: 'nearest' })
  } else {
    strip?.querySelector<HTMLElement>('[aria-current="true"]')?.focus({ preventScroll: true })
  }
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
  try {
    answerPanelOpen.value = localStorage.getItem(ANSWER_PANEL_STORAGE_KEY) === '1'
  } catch { /* 本机偏好不可用时保持默认收起。 */ }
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
      <template #feedback>
        <FeedbackBanner
          v-if="deepSaveRefresh?.state === 'failed' || hasRetainedContentError || batchRefreshRequired"
          tone="warning"
          :title="deepSaveRefresh?.state === 'failed' ? '此份评分已保存。页面暂时无法刷新。'
            : batchRefreshRequired ? '本题评分已保存，重新加载后可继续编辑。' : '评分内容刷新失败'"
          :description="reviewStore.errorMessage"
          :action-label="reviewStore.itemLoadState === 'loading' ? undefined : '重新加载'"
          @action="retry"
        />
      </template>
    </PageHeader>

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
      title="本场还没有可复核的题目"
      description="可到考试批改查看答卷和预检进度。"
    ><template #actions><AppButton @click="openGradingRun">查看批改进度</AppButton></template></StatePanel>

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
      :session-id="sessionStore.selectedSessionId"
      :questions="reviewStore.questions"
      :selected-question-id="selectedQuestionIdForView"
      :items="reviewStore.pageItems"
      :queue-items="reviewStore.filteredItems"
      :image-aspects="batchImageAspects"
      @image-aspect="(url, aspect) => batchImageAspects[url] = aspect"
      :search="reviewStore.search"
      :search-students="reviewStore.searchStudents"
      :scope="reviewStore.scope"
      :sort="reviewStore.sort"
      :page="reviewStore.page"
      :total-pages="reviewStore.totalPages"
      :filtered-total="reviewStore.filteredItems.length"
      :loading="reviewStore.itemLoadState === 'loading'"
      :submitting="batchSubmitting"
      :refresh-required="batchRefreshRequired"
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

    <Teleport to="body">
      <Transition name="fx-disclosure-popover">
        <ReviewAnswerPanel v-if="answerPanelOpen && sessionStore.selectedSessionId && hasValidatedQuestion && !isImportSession"
          :session-id="sessionStore.selectedSessionId" :question-id="selectedQuestionIdForView" @close="answerPanelOpen = false" />
      </Transition>
    </Teleport>
    <ReviewFeedbackToast
      :message="feedback"
      :tone="feedbackTone"
      :reload="batchConflict"
      @reload="retry"
      @dismiss="feedback = ''"
    />
  </section>
</template>
