<script setup lang="ts">
import { vContentChange, vSelectInput } from '../../lib/utils'
import { Option as TOption, Switch as TSwitch } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, nextTick, ref, watch } from 'vue'
import { useResizeObserver } from '@vueuse/core'
import { ChevronLeft, ChevronRight } from '@lucide/vue'

import {
  resolveReviewItem,
  type ReviewConfirmInput,
  type ReviewItemLike,
  type ReviewQuestionSummary,
  type ReviewRubricSection,
} from '../../api/review'
import {
  reviewDraftKey,
  reviewDraftRevision,
  reviewDraftIssue,
  submittedSteps,
  useReviewDraftStore,
} from '../../stores/review-drafts'
import type { ReviewScope, ReviewSort } from '../../stores/review-queue'
import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import ReviewAnswerSheet from './ReviewAnswerSheet.vue'
import AppIcon from '../shell/AppIcon.vue'
import StudentSearchInput from '../students/StudentSearchInput.vue'
import { emptyStudentSearch, type StudentSearchFilter, type StudentSearchOption } from '../../utils/student-search'
import ReviewShortcutGuide from './ReviewShortcutGuide.vue'
import { loadReviewRubric } from './review-rubric-cache'
import { pendingCount, questionStatus, reviewStatus } from './review-status'
import { isSpotCheckScope, spotCheckLabel } from './spot-check'

const props = defineProps<{
  sessionId: number
  questions: ReviewQuestionSummary[]
  selectedQuestionId: string
  items: ReviewItemLike[]
  queueItems: ReviewItemLike[]
  imageAspects: Record<string, number>
  search: StudentSearchFilter
  searchStudents: StudentSearchOption[]
  scope: ReviewScope
  sort: ReviewSort
  page: number
  totalPages: number
  filteredTotal: number
  loading: boolean
  submitting: boolean
  refreshRequired?: boolean
  answerPanelOpen?: boolean
}>()

const emit = defineEmits<{
  selectQuestion: [questionId: string]
  updateSearch: [value: StudentSearchFilter]
  updateScope: [value: ReviewScope]
  updateSort: [value: ReviewSort]
  updatePage: [value: number]
  openItem: [reviewItemId: string]
  focusScore: [reviewItemId: string]
  imageAspect: [cropUrl: string, aspect: number]
  confirmBatch: [inputs: ReviewConfirmInput[], draftKeys: string[], items: ReviewItemLike[]]
  toggleAnswerPanel: []
}>()

const draftStore = useReviewDraftStore()
const root = ref<HTMLElement | null>(null)
const rubric = ref<ReviewRubricSection | null>(null)
const rubricState = ref<'loading' | 'ready' | 'error'>('loading')
let rubricGeneration = 0
const currentQuestion = computed(() => props.questions.find((entry) => entry.question_id === props.selectedQuestionId))
const wideAnswers = computed(() => props.items.some((item) =>
  (props.imageAspects[item.media.crop_url ?? ''] ?? 0) >= 3,
))
const hasSearch = computed(() => !!props.search.text || props.search.studentId !== null)
const scroller = ref<HTMLElement>()
const showMarks = ref(true)
const dirtyCount = computed(() => props.queueItems.filter(item => draftStore.drafts[reviewDraftKey(item)]?.dirty).length)
const selectedQuestionLayout = computed<'compact' | 'expanded'>(() => {
  const questionType = props.questions
    .find((question) => question.question_id === props.selectedQuestionId)
    ?.question_type
    ?.trim()
    .toLocaleLowerCase()
  return questionType === 'choice' || questionType === 'fill_blank'
    ? 'compact'
    : 'expanded'
})
const orderedQuestions = computed(() => [...props.questions].sort((left, right) =>
  left.question_id.localeCompare(right.question_id, 'zh-CN', { numeric: true })))
const nextPending = computed(() => {
  const entries = orderedQuestions.value
  const start = entries.findIndex((entry) => entry.question_id === props.selectedQuestionId)
  for (let offset = 1; offset < entries.length; offset += 1) {
    const entry = entries[(start + offset) % entries.length]!
    if (pendingCount(entry) > 0) return entry.question_id
  }
  return null
})

function questionKeys(event: KeyboardEvent): void {
  if (event.altKey || event.ctrlKey || event.metaKey || event.isComposing || event.defaultPrevented) return
  const index = orderedQuestions.value.findIndex(q => q.question_id === props.selectedQuestionId)
  const target = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: orderedQuestions.value.length - 1 }
  if (!Object.hasOwn(target, event.key)) return
  event.preventDefault()
  const next = orderedQuestions.value[target[event.key as keyof typeof target]]
  if (!next) return
  emit('selectQuestion', next.question_id)
  void nextTick(() => root.value?.querySelector<HTMLElement>('.review-question-chip[aria-current="true"]')?.focus())
}

function clearSearch(): void {
  emit('updateSearch', { ...emptyStudentSearch })
  void nextTick(() => root.value?.querySelector<HTMLInputElement>('#review-search')?.focus())
}

function firstIssue(): void {
  const item = invalidItems.value[0]
  if (item) void focusScore(itemKey(item))
}
function questionTitle(question: ReviewQuestionSummary): string {
  return `${question.question_id}，待人工 ${question.ungraded_count ?? 0}，处理失败 ${question.failed_count ?? 0}，待复核 ${question.needs_review_count}，AI 已评 ${question.ai_ready_count ?? 0}，教师已确认 ${question.teacher_confirmed_count ?? 0}，总计 ${question.total_count}，满分 ${question.max_score}`
}
const actionableItems = computed(() =>
  props.queueItems.filter((item) => {
    const resolved = resolveReviewItem(item)
    if (resolved.teacher_locked) return false
    const draft = draftStore.drafts[reviewDraftKey(item)] ?? draftStore.ensureDraft(item)
    return resolved.score_status !== 'ai_ready' || draft.dirty
  }),
)
const invalidItems = computed(() => actionableItems.value.filter((item) => {
  const resolved = resolveReviewItem(item)
  const draft = draftStore.drafts[reviewDraftKey(item)] ?? draftStore.ensureDraft(item)
  return reviewDraftIssue(draft, resolved.max_score) !== null
}))
const submitDisabled = computed(() =>
  props.loading
  || props.refreshRequired
  || rubricState.value === 'loading'
  || props.submitting
  || actionableItems.value.length === 0
  || invalidItems.value.length > 0,
)

function onScope(value: unknown): void {
  emit('updateScope', value as ReviewScope)
}

function onSort(value: unknown): void {
  emit('updateSort', value as ReviewSort)
}

function itemKey(item: ReviewItemLike): string {
  return resolveReviewItem(item).review_item_id
}

async function focusScore(reviewItemId: string): Promise<void> {
  await nextTick()
  const card = [...(root.value?.querySelectorAll<HTMLElement>(
    '[data-review-item-id]',
  ) ?? [])].find((entry) => entry.dataset.reviewItemId === reviewItemId)
  const input = card?.querySelector<HTMLInputElement>(
    '[data-score-position][aria-invalid="true"]:not(:disabled)',
  )
    ?? card?.querySelector<HTMLInputElement>('[data-score-position]:not(:disabled)')
  if (input) {
    input.focus()
    return
  }
  emit('focusScore', reviewItemId)
}

function submitBatch(focusInvalid = false): void {
  if (
    props.loading
    || props.refreshRequired
    || rubricState.value === 'loading'
    || props.submitting
    || actionableItems.value.length === 0
  ) return
  const firstInvalid = invalidItems.value[0]
  if (firstInvalid) {
    if (focusInvalid) firstIssue()
    return
  }
  const inputs: ReviewConfirmInput[] = []
  const draftKeys: string[] = []
  const submittedItems: ReviewItemLike[] = []

  for (const item of actionableItems.value) {
    const resolved = resolveReviewItem(item)
    const draft = draftStore.drafts[reviewDraftKey(item)] ?? draftStore.ensureDraft(item)
    const issue = reviewDraftIssue(draft, resolved.max_score)
    if (issue !== null) return
    const note = draft.note.trim()
    inputs.push({
      review_item_id: resolved.review_item_id,
      expected_revision: reviewDraftRevision(draft),
      student_id: resolved.student_id,
      result_id: resolved.result_id,
      detail_id: resolved.detail_id,
      score_awarded: Number(draft.scoreText.trim()),
      ...(note ? { deduction_reason: note } : {}),
      ...(draft.stepScores ? { step_scores: submittedSteps(draft) } : {}),
    })
    draftKeys.push(draft.key)
    submittedItems.push(item)
  }

  emit('confirmBatch', inputs, draftKeys, submittedItems)
}

function onScoreKeydown(event: KeyboardEvent): void {
  if (props.loading || props.submitting || event.repeat) {
    event.preventDefault()
    return
  }
  const direction = event.key === 'Tab' && event.shiftKey ? -1 : 1
  const inputs = [...(root.value?.querySelectorAll<HTMLInputElement>('[data-score-position]:not(:disabled)') ?? [])]
  // 明细中的给分框映射回原卡片，只遍历一次当前批次的红框。
  const origin = event.target as HTMLInputElement
  const mirror = origin.dataset.scoreMirror
  const currentIndex = mirror ? inputs.findIndex(input => input.id === mirror) : inputs.indexOf(origin)
  event.preventDefault()
  if (currentIndex < 0) return
  const target = direction > 0 ? inputs.slice(currentIndex + 1).find((input) => input.dataset.reviewRed === 'true')
    : inputs.slice(0, currentIndex).reverse().find((input) => input.dataset.reviewRed === 'true')
  if (target) {
    const inPanel = mirror && origin.closest('.batch-comparison')
      ?.querySelector<HTMLInputElement>(`[data-score-mirror="${target.id}"]`)
    const next = inPanel || target
    next.focus()
    next.select()
    return
  }
  if (event.key === 'Enter' && direction > 0) {
    event.preventDefault()
    submitBatch(true)
  }
}

watch(
  [() => props.queueItems, rubric],
  () => props.queueItems.forEach((item) => { draftStore.ensureDraft(item); draftStore.ensureSteps(item, rubric.value) }),
  { immediate: true },
)
function scrollToSelectedQuestion(): void {
  const strip = root.value?.querySelector<HTMLElement>('.review-question-strip')
  const selected = strip?.querySelector<HTMLElement>('[aria-current="true"]')
  if (!strip || !selected) return
  const visible = strip.getBoundingClientRect()
  const chip = selected.getBoundingClientRect()
  if (chip.right > visible.right) strip.scrollLeft += chip.right - visible.right
  else if (chip.left < visible.left) strip.scrollLeft += chip.left - visible.left
}
useResizeObserver(root, scrollToSelectedQuestion)
watch([() => props.selectedQuestionId, () => props.questions], async () => {
  await nextTick()
  scrollToSelectedQuestion()
}, { immediate: true })
watch([() => props.page, () => props.selectedQuestionId, () => props.sort, () => props.scope, () => props.search], () => {
  if (scroller.value) scroller.value.scrollTop = 0
}, { flush: 'post' })

async function readRubric(): Promise<void> {
  const { sessionId: session, selectedQuestionId: question } = props
  const generation = ++rubricGeneration
  rubric.value = null
  if (!session || !question || selectedQuestionLayout.value === 'compact') { rubricState.value = 'ready'; return }
  rubricState.value = 'loading'
  try {
    const loaded = await loadReviewRubric(session, question)
    if (generation !== rubricGeneration) return
    rubric.value = loaded
    rubricState.value = 'ready'
  } catch { if (generation === rubricGeneration) rubricState.value = 'error' }
}
watch([() => props.sessionId, () => props.selectedQuestionId], readRubric, { immediate: true })
</script>

<template>
  <section
    ref="root"
    class="review-batch-workspace"
    data-testid="review-batch-workspace"
    :aria-busy="loading ? 'true' : 'false'"
  >
    <div class="review-question-strip-wrap">
      <nav class="review-question-strip" data-testid="question-strip" aria-label="按题号选择复核内容" @keydown="questionKeys">
        <button v-for="question in orderedQuestions" :key="question.question_id" type="button"
          class="review-question-chip" :data-question-id="question.question_id" :data-status="questionStatus(question)"
          :style="{ '--review-status-color': reviewStatus[questionStatus(question)].color }"
          :title="questionTitle(question)" :aria-label="questionTitle(question)"
          :aria-current="question.question_id === selectedQuestionId ? 'true' : undefined"
          :tabindex="question.question_id === selectedQuestionId ? 0 : -1"
          @click="emit('selectQuestion', question.question_id)">
          <i class="review-question-chip__dot" aria-hidden="true"></i>
          <strong>{{ question.question_id }}</strong><span v-if="pendingCount(question)">剩 {{ pendingCount(question) }}</span>
        </button>
      </nav>
      <AppButton v-if="nextPending" size="small" class="review-question-next" :title="`切换到 ${nextPending}`"
        @click="emit('selectQuestion', nextPending)">下一道待处理 <ChevronRight :size="15" aria-hidden="true" /></AppButton>
    </div>

    <div class="review-batch-toolbar" aria-label="批量复核筛选">
      <StudentSearchInput class="review-batch-toolbar__search" label="搜索学生" input-id="review-search" test-id="review-search"
        :loading="loading" placeholder="姓名、学号、班级或拼音"
        :model-value="search" :students="searchStudents" @update:model-value="emit('updateSearch', $event)">
        <template #prefix>
          <AppIcon name="search" :size="14" class="review-batch-toolbar__search-icon" />
        </template>
      </StudentSearchInput>
      <label for="review-scope">
        <span class="sr-only">显示范围</span>
        <TSelect v-select-input class="app-select" id="review-scope" :value="scope" @change="onScope">
          <TOption v-if="isSpotCheckScope(scope)" :value="scope" :label="spotCheckLabel(scope)" />
          <TOption value="all" label="全部答卷" />
          <TOption value="teacher_pending" label="教师待处理" />
          <TOption value="ungraded" label="仅未批" />
          <TOption value="ai_review" label="仅 AI 待复核" />
          <TOption value="teacher_final" label="仅教师已确认" />
        </TSelect>
      </label>
      <label for="review-sort">
        <span class="sr-only">排序</span>
        <TSelect v-select-input class="app-select" id="review-sort" :value="sort" @change="onSort">
          <TOption value="risk" label="复核风险优先" />
          <TOption value="student_code" label="按学号" />
          <TOption value="student_name" label="按姓名" />
        </TSelect>
      </label>
      <label class="review-batch-toolbar__marks"><TSwitch v-model="showMarks" size="small" aria-label="批改标记" />批改标记</label>
      <div class="review-batch-toolbar__side">
        <div v-if="currentQuestion" class="review-batch-progress">
          <span>已确认 {{ currentQuestion.teacher_confirmed_count ?? 0 }}/{{ currentQuestion.total_count }} · 待处理 {{ pendingCount(currentQuestion) }}</span>
          <progress :value="currentQuestion.teacher_confirmed_count ?? 0" :max="currentQuestion.total_count || 1" aria-label="本题确认进度" />
        </div>
        <AppButton size="small" class="review-deep-workspace__panel-toggle" :aria-expanded="answerPanelOpen === true" aria-haspopup="dialog" @click="emit('toggleAnswerPanel')">
          <template #leading><AppIcon name="book-open" :size="15" /></template>题目与答案
        </AppButton>
        <ReviewShortcutGuide mode="batch" />
      </div>
      <FeedbackBanner v-if="rubricState === 'error'" tone="warning"
        description="评分标准暂时无法读取，仍可查看和编辑当前分数。" action-label="重试" @action="readRubric" />
    </div>
    <div ref="scroller" class="review-batch-body">
    <div v-content-change="page" class="review-batch-grid-wrap">
    <StatePanel
      v-if="items.length === 0 && loading"
      kind="loading"
      title="正在读取本题答卷"
    />
    <StatePanel
      v-else-if="items.length === 0"
      kind="empty"
      :title="hasSearch ? '当前范围没有匹配的学生' : scope === 'teacher_pending' ? '本题没有待处理答卷' : '当前范围没有答卷'"
    >
      <template #actions>
        <AppButton v-if="hasSearch" @click="clearSearch">清空搜索</AppButton>
        <AppButton v-if="scope !== 'all'" @click="onScope('all')">查看全部答卷</AppButton>
        <AppButton v-if="!hasSearch && nextPending" @click="emit('selectQuestion', nextPending)">处理 {{ nextPending }}</AppButton>
      </template>
    </StatePanel>
    <div
      v-else
      class="review-contact-sheet"
      data-testid="review-contact-sheet"
      :data-question-layout="selectedQuestionLayout"
      :data-image-layout="wideAnswers ? 'wide' : 'standard'"
    >
      <ReviewAnswerSheet
        v-for="(item, index) in items"
        :key="itemKey(item)"
        :item="item"
        :position="index"
        :show-marks="showMarks"
        :submitting="submitting || refreshRequired === true || rubricState === 'loading'"
        :rubric="rubric"
        @open-item="emit('openItem', $event)"
        @score-keydown="onScoreKeydown"
        :known-aspect="imageAspects[item.media.crop_url ?? '']"
        @image-aspect="(url, aspect) => emit('imageAspect', url, aspect)"
      />
    </div>

    </div>
    </div>

    <footer class="review-batch-actions">
      <div>
        <strong>{{ loading ? '正在读取答卷…' : `当前范围 ${filteredTotal} 份` }}<template v-if="!loading && dirtyCount"> · {{ dirtyCount }} 份草稿未确认</template></strong>
        <span v-if="refreshRequired">上次保存已完成，等待重新读取评分</span>
        <span v-else-if="!loading && actionableItems.length">{{ totalPages > 1 ? '包含全部批次' : '确认范围' }} · {{ actionableItems.length }} 份待处理或已修改的答卷</span>
        <span v-else-if="!loading && filteredTotal">当前范围没有需要确认的评分</span>
      </div>
    <nav v-if="totalPages > 1" class="review-batch-pagination" aria-label="答卷批次">
      <AppButton type="button" :disabled="page <= 1" variant="secondary" size="small" @click="emit('updatePage', page - 1)">
        <ChevronLeft :size="15" aria-hidden="true" /> 上一批
      </AppButton>
      <span>第 {{ page }} / {{ totalPages }} 批</span>
      <AppButton type="button" :disabled="page >= totalPages" variant="secondary" size="small" @click="emit('updatePage', page + 1)">
        下一批 <ChevronRight :size="15" aria-hidden="true" />
      </AppButton>
    </nav>

      <div class="review-batch-confirm">
      <AppButton v-if="invalidItems.length && !refreshRequired" size="small" :disabled="loading || submitting" @click="firstIssue">
        定位待修正分数（{{ invalidItems.length }} 份）
      </AppButton>
      <AppButton
        type="button"
        data-testid="confirm-batch"
        :disabled="submitDisabled"
        :loading="submitting"
        loading-label="正在确认本题"
        variant="primary" @click="submitBatch()"
      >
        确认本题处理结果<template v-if="actionableItems.length">（{{ actionableItems.length }}）</template>
      </AppButton>
      </div>
    </footer>
  </section>
</template>
