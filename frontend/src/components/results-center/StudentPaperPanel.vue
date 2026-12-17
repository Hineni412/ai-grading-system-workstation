<script setup lang="ts">
import { Check, ChevronLeft, ChevronRight, Grid2x2, Minus, Plus } from '@lucide/vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import { itemHeatStyle, shortQuestionId } from './matrix-inspection'
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { importCards, type ImportCardPage } from '../../api/score-import'
import type {
  ResultsCenterItem,
  ResultsCenterResponse,
  ResultsCenterStudent,
} from '../../api/results-center'
import {
  type ResolvedReviewItem,
  type ReviewRubricPoint,
  type ReviewRubricSection,
} from '../../api/review'
import type { PageRole, RegionWorkspace } from '../../api/template-regions'
import {
  canReviewSteps,
  reviewDraftIssue,
  reviewDraftKey,
  reviewTarget,
  type ReviewTarget,
  stepNeedsReview,
  stepNumber,
  useReviewDraftStore,
  type ReviewStepDraft,
} from '../../stores/review-drafts'
import { dedupeAcceptedAnswers } from '../../utils/answer-dedupe'
import { isRubricOnlyDeduction } from '../../utils/grading-reasons'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import ReviewStepRecord from '../review/ReviewStepRecord.vue'
import PaperMarksLayer from './PaperMarksLayer.vue'
import PaperQuestionFocus from './PaperQuestionFocus.vue'
import StepNotes from './StepNotes.vue'
import StepMarksLayer from './StepMarksLayer.vue'
import StepMarkRail from './StepMarkRail.vue'
import { provideStepFocus } from './step-focus'
import {
  answerMarksFor,
  blankCaption,
  buildStepMarks,
  extraExplanation,
  reviewAnswerText,
  teacherStepsFor,
  type StepMark,
} from './step-marks'
import {
  formatScore,
  isCompleteStudent,
  resolvedItemScore,
} from './results-overview'
import {
  invalidateStudentPaperData,
  studentPaperDataFor,
  unexpectedLosses,
  paperMarks,
  importedPaperMarks,
  itemMarkState,
  paperPageTotal,
  regionWorkspaceFor,
  resultIdOf,
  scoreStatusLabel,
  type PaperMark,
} from './student-paper'
import { invalidateSessionResults } from './session-results-cache'

const props = defineProps<{
  sessionId: number
  results: ResultsCenterResponse
  student: ResultsCenterStudent
  items: ResultsCenterItem[]
  initialItemKey?: string | null
  startOnPage?: boolean
  editable?: boolean
  imported?: boolean
  assignmentRevision?: number
  refreshingSavedScore?: boolean
}>()

const emit = defineEmits<{
  review: [item: ResultsCenterItem]
  saved: [target: ReviewTarget, isCurrent: () => boolean]
  reload: [target: ReviewTarget, isCurrent: () => boolean]
  'selection-change': []
}>()

const draftStore = useReviewDraftStore()

const page = ref<PageRole>('front')
const scale = ref(1)
const view = ref<'question' | 'page'>('question')
const selectedItemKey = ref<string | null>(null)
const { active: activeStepKey, pinned, hover, select, reset } = provideStepFocus(() => selectedItemKey.value)
const marksVisible = ref(true)
watch(marksVisible, visible => { if (!visible) reset() })
const paperScroll = ref<HTMLDivElement | null>(null)
const paperImage = ref<HTMLImageElement | null>(null)
const paperList = ref<HTMLElement | null>(null)
const scoreGrid = ref<HTMLElement | null>(null)

const workspace = ref<RegionWorkspace | null>(null)
const cards = ref<ImportCardPage[]>([])
const workspaceState = ref<'loading' | 'ready' | 'error'>('loading')
let workspaceRequest = 0

function loadWorkspace(): void {
  workspaceRequest += 1
  const request = workspaceRequest
  workspaceState.value = 'loading'
  if (props.imported) {
    cards.value = []
    importCards.list(props.sessionId, props.student.student_id)
      .then((data) => {
        if (request !== workspaceRequest) return
        cards.value = data.items
        workspaceState.value = 'ready'
      })
      .catch(() => {
        if (request === workspaceRequest) workspaceState.value = 'error'
      })
    return
  }
  regionWorkspaceFor(props.sessionId)
    .then((data) => {
      if (request !== workspaceRequest) return
      workspace.value = data
      workspaceState.value = 'ready'
    })
    .catch(() => {
      if (request === workspaceRequest) workspaceState.value = 'error'
    })
}
loadWorkspace()

const resultId = computed(() => resultIdOf(props.student))
const failedPageUrls = ref(new Set<string>())
const failedCropUrl = ref<string | null>(null)

const marks = computed<PaperMark[]>(() => {
  if (workspaceState.value !== 'ready') return []
  if (props.imported) return importedPaperMarks(cards.value, props.items)
  if (workspace.value === null) return []
  return paperMarks(
    workspace.value.formal_regions,
    workspace.value.template.pages,
    props.items,
  )
})

function pageTotal(role: PageRole): number | null {
  const mappedItems = new Set(marks.value.flatMap((mark) => mark.items.map((item) => item.review_item_id)))
  if (props.items.some((item) => !mappedItems.has(item.review_item_id))) return null
  return paperPageTotal(marks.value, role)
}

function pageLabel(role: PageRole, label: string): string {
  const total = pageTotal(role)
  return total === null ? label : `${label} · ${formatScore(total)} 分`
}

const markByItem = computed(() => {
  const map = new Map<string, PaperMark>()
  for (const mark of marks.value) {
    for (const item of mark.items) map.set(item.review_item_id, mark)
  }
  return map
})

const unexpectedIds = computed(() => {
  const peers = props.results.students.filter(
    (peer) => (peer.class_name ?? '') === (props.student.class_name ?? '')
      && isCompleteStudent(peer),
  )
  return new Set(
    unexpectedLosses(props.student, peers).map((loss) => loss.questionId),
  )
})

const selectedItem = computed(() => (
  props.items.find(
    (item) => item.review_item_id === selectedItemKey.value,
  ) ?? null
))

const selectedMark = computed(() => (
  selectedItemKey.value === null
    ? null
    : (markByItem.value.get(selectedItemKey.value) ?? null)
))

const highlightedItemKeys = computed(() => new Set(
  (props.imported ? selectedMark.value?.items ?? [] : []).map((item) => item.review_item_id),
))

const deduction = ref<{
  key: string | null
  state: 'idle' | 'loading' | 'ready' | 'error'
  text: string | null
}>({ key: null, state: 'idle', text: null })
let deductionRequest = 0

function ensureDeduction(item: ResultsCenterItem): void {
  const request = ++deductionRequest
  const resolved = resolvedItemScore(item)
  if (resolved !== null && resolved >= item.max_score) {
    deduction.value = { key: item.review_item_id, state: 'ready', text: '满分' }
    return
  }
  deduction.value = { key: item.review_item_id, state: 'loading', text: null }
  studentPaperDataFor(props.results).items(item.question_id)
    .then((items) => {
      if (request !== deductionRequest) return
      const match = items.find(
        (entry) => entry.review_item_id === item.review_item_id,
      ) ?? items.find((entry) => entry.student_id === props.student.student_id)
      deduction.value = {
        key: item.review_item_id,
        state: 'ready',
        text: match?.deduction_reason ?? match?.error_summary ?? null,
      }
    })
    .catch(() => {
      if (request === deductionRequest) {
        deduction.value = { key: item.review_item_id, state: 'error', text: null }
      }
    })
}

const deductionText = computed(() => {
  const item = selectedItem.value
  if (item === null || deduction.value.key !== item.review_item_id) return ''
  if (deduction.value.state !== 'ready') {
    return deduction.value.state === 'error'
      ? '扣分理由暂时无法读取'
      : '正在读取扣分理由…'
  }
  const reason = deduction.value.text
  if (selectedReviewItem.value && !selectedReviewItem.value.teacher_locked
    && reviewContext.value.rubric?.points.length && isRubricOnlyDeduction(reason)) return ''
  return reason ?? '无扣分说明'
})

// 展开行的复核上下文：复核条目按 review_item_id 严格对应
// （student_id 兜底只用于上方扣分理由），与成绩快照同源缓存。
const reviewContext = ref<{
  key: string | null
  state: 'idle' | 'loading' | 'ready'
  item: ResolvedReviewItem | null
  rubric: ReviewRubricSection | null
  rubricFailed: boolean
}>({ key: null, state: 'idle', item: null, rubric: null, rubricFailed: false })
let reviewContextRequest = 0
let activeReviewRead: { results: ResultsCenterResponse; itemId: string; promise: Promise<boolean> } | null = null

const selectedReviewItem = computed(() => {
  const item = reviewContext.value.item
  return item?.review_item_id === selectedItemKey.value ? item : null
})
const recognizedAnswer = computed(() => reviewAnswerText(selectedReviewItem.value))

function originalPageUrl(role: PageRole): string | null {
  const media = selectedReviewItem.value?.media
  if (!props.imported && media) {
    return role === 'front' ? media.original_front_url : media.original_back_url
  }
  const id = (props.imported ? null : selectedItem.value?.result_id) ?? resultId.value
  return id === null ? null : `/api/sessions/${props.sessionId}/results/${id}/pages/${role}`
}

const pageUrl = computed(() => originalPageUrl(page.value))
const imageAvailable = computed(() => (
  pageUrl.value !== null && !failedPageUrls.value.has(pageUrl.value)
  && (!props.imported || (workspaceState.value === 'ready'
    && cards.value.filter((card) => card.card_side === page.value).length === 1))
))

const panelStepMarks = computed<StepMark[]>(() => {
  const item = selectedReviewItem.value
  return item ? buildStepMarks(item, reviewContext.value.rubric, teacherStepsFor(item)) : []
})
const attentionSteps = computed(() => panelStepMarks.value.filter(mark => mark.tone !== 'success'))
const blank = computed(() => selectedReviewItem.value ? blankCaption(selectedReviewItem.value) : '')
function markFor(point: ReviewRubricPoint) {
  return panelStepMarks.value.find(m => m.box && m.stepId === point.step_id && (!m.partId || m.partId === point.part_id))
}
function onPointClick(point: ReviewRubricPoint, event: MouseEvent) {
  if ((event.target as Element).closest('button,input,details,select,textarea,a,label')) return
  const mark = markFor(point)
  if (mark) select(mark.key)
}
watch([activeStepKey, pinned], ([key, fixed]) => {
  if (!key || !fixed) return
  marksVisible.value = true
  if (!showQuestionView.value && activePageStep.value) void nextTick(scrollToSelectedMark)
})
const summaryReason = computed(() => extraExplanation(deductionText.value, attentionSteps.value))
const pageStepMarks = computed(() => panelStepMarks.value.filter((mark) => mark.box?.page === page.value))
const activePageStep = computed(() => pageStepMarks.value.find(mark => mark.key === activeStepKey.value))
const answerOnPage = computed(() => {
  const item = selectedReviewItem.value
  if (!item) return null
  const rubric = reviewContext.value.rubric
  return answerMarksFor(item, rubric, null, page.value)[0]
    ?? answerMarksFor(item, rubric, null, page.value === 'front' ? 'back' : 'front')[0]
    ?? null
})
const pageAnswerMarks = computed(() => selectedReviewItem.value
  ? answerMarksFor(selectedReviewItem.value, reviewContext.value.rubric, null, page.value)
  : [])

const importedMarksOnPage = computed(() => props.imported
  ? marks.value.filter((mark) => mark.page === page.value)
  : [])

// 按入口选择本题或整页。本题裁剪不可用时回退到整页。
const focusCropUrl = computed(() => selectedReviewItem.value?.media.crop_url ?? null)
const hasFocusCrop = computed(() => (
  focusCropUrl.value !== null && focusCropUrl.value !== failedCropUrl.value
))
const showQuestionView = computed(() => (
  view.value === 'question'
  && selectedItem.value !== null
  && (reviewContext.value.state === 'loading' || hasFocusCrop.value)
))

const selectedIndex = computed(() => {
  const key = selectedItemKey.value
  if (key === null) return -1
  return props.items.findIndex((entry) => entry.review_item_id === key)
})
const hasPrevItem = computed(() => selectedIndex.value > 0)
const hasNextItem = computed(() => (
  selectedIndex.value >= 0 && selectedIndex.value < props.items.length - 1
))
function openPage(role: PageRole) {
  page.value = role
  view.value = 'page'
  void nextTick(() => {
    if (selectedMark.value?.page === role) scrollToSelectedMark()
    else if (paperScroll.value) paperScroll.value.scrollTop = 0
  })
}

const rubricParts = computed(() => {
  const parts = new Map<string, {
    partId: string
    label: string
    reference: ReviewRubricPoint
    points: { point: ReviewRubricPoint; index: number }[]
  }>()
  ;(reviewContext.value.rubric?.points ?? []).forEach((point, index) => {
    const part = parts.get(point.part_id)
    if (part) {
      part.points.push({ point, index })
    } else {
      parts.set(point.part_id, {
        partId: point.part_id,
        label: point.part_label,
        reference: point,
        points: [{ point, index }],
      })
    }
  })
  return [...parts.values()]
})

const contextEditable = computed(() => {
  const { state, item } = reviewContext.value
  const row = selectedItem.value
  return props.editable === true
    && state === 'ready'
    && item !== null
    && row !== null
    && row.combined_group !== true
    && item.session_id === props.sessionId && item.student_id === props.student.student_id
    && item.review_item_id === row.review_item_id && item.question_id === row.question_id
    && item.result_id === row.result_id && item.detail_id === row.detail_id
})

const currentDraft = computed(() => {
  const item = reviewContext.value.item
  if (!contextEditable.value || item === null) return null
  return draftStore.drafts[reviewDraftKey(item)] ?? null
})

const draftIssue = computed(() => {
  const draft = currentDraft.value
  const item = reviewContext.value.item
  if (draft === null || item === null) return null
  return reviewDraftIssue(draft, item.max_score)
})

const submitting = ref(false)
const submitFailed = ref<'' | 'conflict' | 'error'>('')
let selectionVersion = 0
watch([
  () => props.sessionId, () => props.student.student_id, selectedItemKey,
  () => selectedItem.value?.question_id, () => selectedItem.value?.result_id, () => selectedItem.value?.detail_id,
], () => {
  selectionVersion += 1
  submitFailed.value = ''
  emit('selection-change')
}, { flush: 'sync' })

const saveVisible = computed(() => {
  const draft = currentDraft.value
  const item = reviewContext.value.item
  return draft !== null && item !== null
    && (draft.dirty || item.score_status === 'ai_review')
})

const saveDisabled = computed(() => draftIssue.value !== null || submitting.value || props.refreshingSavedScore === true)

function hasUnsavedDraft(item: ResultsCenterItem): boolean {
  return draftStore.drafts[`review-item:${item.review_item_id}`]?.dirty === true
}

function prepareDraft(): void {
  const item = reviewContext.value.item
  if (!contextEditable.value || item === null) return
  const draft = draftStore.ensureDraft(item)
  if (canReviewSteps(item, reviewContext.value.rubric) && !draft.stepScores) {
    draftStore.ensureSteps(item, reviewContext.value.rubric)
  }
}

async function loadReviewContext(item: ResultsCenterItem): Promise<boolean> {
  const request = ++reviewContextRequest
  reviewContext.value = {
    key: item.review_item_id,
    state: 'loading',
    item: null,
    rubric: null,
    rubricFailed: false,
  }
  const data = studentPaperDataFor(props.results)
  const [items, rubricResult] = await Promise.all([
    data.items(item.question_id).then(
      (items) => items,
      () => null,
    ),
    data.rubric(item.question_id).then(
      (rubric) => ({ rubric, failed: false }),
      () => ({ rubric: null, failed: true }),
    ),
  ])
  if (request !== reviewContextRequest) return false
  reviewContext.value = {
    key: item.review_item_id,
    state: 'ready',
    item: items?.find(
      entry => entry.review_item_id === item.review_item_id,
    ) ?? null,
    rubric: rubricResult.rubric,
    rubricFailed: rubricResult.failed,
  }
  prepareDraft()
  void nextTick(scrollToSelectedRow)
  return reviewContext.value.item !== null
}

function readReviewSelection(): Promise<boolean> {
  const row = selectedItem.value
  if (row === null) return Promise.resolve(false)
  if (activeReviewRead?.results === props.results && activeReviewRead.itemId === row.review_item_id) {
    return activeReviewRead.promise
  }
  ensureDeduction(row)
  const promise = loadReviewContext(row).finally(() => {
    if (activeReviewRead?.promise === promise) activeReviewRead = null
  })
  activeReviewRead = { results: props.results, itemId: row.review_item_id, promise }
  return promise
}

defineExpose({ readReviewSelection, selectedItemKey, submitting, view })

async function submitReviewContext(): Promise<void> {
  const item = reviewContext.value.item
  const draft = currentDraft.value
  if (item === null || draft === null || saveDisabled.value) return
  const target = reviewTarget(item)
  const submittedResults = props.results
  const version = selectionVersion
  const isCurrent = () => version === selectionVersion
  submitting.value = true
  submitFailed.value = ''
  try {
    const outcome = await draftStore.confirmSingle(item, draft)
    if (outcome === 'saved') {
      invalidateSessionResults(target.sessionId)
      invalidateStudentPaperData(submittedResults)
      if (isCurrent()) emit('saved', target, isCurrent)
    } else if (isCurrent()) submitFailed.value = outcome
  } finally {
    submitting.value = false
  }
}

function resetDraft(): void {
  const item = reviewContext.value.item
  if (item === null) return
  draftStore.markConfirmed(reviewDraftKey(item))
  submitFailed.value = ''
  prepareDraft()
}

function discardDraft(): void {
  const item = reviewContext.value.item
  if (item === null) return
  const version = selectionVersion
  draftStore.markConfirmed(reviewDraftKey(item))
  submitFailed.value = ''
  emit('reload', reviewTarget(item), () => version === selectionVersion)
}

function pointStep(point: ReviewRubricPoint): ReviewStepDraft | undefined {
  return currentDraft.value?.stepScores?.find(
    (step) => step.partId === point.part_id && step.stepId === point.step_id,
  )
}

function updatePointScore(point: ReviewRubricPoint, event: Event): void {
  const draft = currentDraft.value
  if (!draft?.stepScores) return
  const input = event.target as HTMLInputElement
  const raw = input.value.trim()
  const normalized = /^\d+$/.test(raw) ? String(Number(raw)) : raw
  const index = draft.stepScores.findIndex(
    (step) => step.partId === point.part_id && step.stepId === point.step_id,
  )
  if (index < 0) return
  draftStore.updateStep(draft.key, index, { scoreText: normalized })
  input.value = normalized
}

function updateTotalScore(event: Event): void {
  const draft = currentDraft.value
  if (draft === null || draft.stepScores) return
  draftStore.updateScore(draft.key, (event.target as HTMLInputElement).value)
}

function selectScore(event: Event): void {
  ;(event.currentTarget as HTMLInputElement).select()
}

function pointTag(point: ReviewRubricPoint): { red: boolean; label: string } {
  const item = reviewContext.value.item
  return item === null
    ? { red: false, label: '' }
    : stepNeedsReview(item, pointStep(point))
}

function dedupedAnswers(point: ReviewRubricPoint): string[] {
  return dedupeAcceptedAnswers(point.accepted_answers, point.standard_answer)
}

function scrollToSelectedRow(): void {
  if (paperList.value) paperList.value.scrollTop = 0
}

function showGrid() {
  const active = scoreGrid.value?.querySelector<HTMLElement>('[aria-pressed="true"]')
  active?.focus({ preventScroll: true })
  scoreGrid.value?.scrollIntoView?.({ block: 'start' })
  active?.scrollIntoView?.({ block: 'nearest' })
}

function scoreHint(item: ResultsCenterItem) {
  return [item.question_id, `${formatScore(resolvedItemScore(item))} / ${formatScore(item.max_score)} 分`,
    scoreStatusLabel(item.score_status), hasUnsavedDraft(item) && '未保存', item.combined_group && '合并给分',
    unexpectedIds.value.has(item.question_id) && '意外失分',
    props.imported && marks.value.length && !markByItem.value.has(item.review_item_id) && '卷面未框选',
  ].filter(Boolean).join(' · ')
}

function scrollToSelectedMark(): void {
  const mark = selectedMark.value
  if (props.imported) {
    if (mark) {
      document.getElementById(`paper-mark-${mark.key}`)
        ?.scrollIntoView?.({ block: 'center', inline: 'center' })
    }
    return
  }
  const image = paperImage.value
  const scroller = paperScroll.value
  if (!image?.naturalWidth || !scroller) return
  const step = activePageStep.value
    ?? pageStepMarks.value.find(entry => entry.tone !== 'success')
    ?? pageStepMarks.value[0]
  const box = step?.box ?? pageAnswerMarks.value[0]?.box ?? (mark?.page === page.value
    ? { x: mark.left / 100, y: mark.top / 100, w: mark.width / 100, h: mark.height / 100 }
    : null)
  if (!box) return
  scroller.scrollTo({
    left: (box.x + box.w / 2) * image.offsetWidth - scroller.clientWidth / 2,
    top: (box.y + box.h / 2) * image.offsetHeight - scroller.clientHeight / 2,
  })
}

function showFullPage(): void {
  const chosen = panelStepMarks.value.find(mark => mark.key === activeStepKey.value)?.box
  const lossBox = attentionSteps.value.find(mark => mark.box)?.box
  const firstBox = panelStepMarks.value.find(mark => mark.box)?.box
  if (chosen) page.value = chosen.page
  else if (lossBox && !pageStepMarks.value.some(mark => mark.tone !== 'success')) page.value = lossBox.page
  else if (firstBox && pageStepMarks.value.length === 0) page.value = firstBox.page
  else if (!firstBox && answerOnPage.value) page.value = answerOnPage.value.box.page
  view.value = 'page'
  void nextTick(scrollToSelectedMark)
}

function showQuestion(): void {
  reset()
  view.value = 'question'
}

function onPageImageError(event: Event): void {
  if (!(event.currentTarget instanceof HTMLImageElement)) return
  const url = event.currentTarget.getAttribute('src')
  if (url) failedPageUrls.value.add(url)
}

function selectItem(item: ResultsCenterItem): void {
  selectedItemKey.value = item.review_item_id
  const mark = markByItem.value.get(item.review_item_id)
  if (mark) page.value = mark.page
  void nextTick(() => {
    scrollToSelectedRow()
    scrollToSelectedMark()
  })
}

// 用户主动选中某题时回到「本题」视图；markByItem 等程序化重定位不切视图。
function selectItemFocused(item: ResultsCenterItem): void {
  selectItem(item)
  showQuestion()
  failedCropUrl.value = null
}

function stepSelectedItem(delta: 1 | -1): void {
  const next = props.items[selectedIndex.value + delta]
  if (next) selectItemFocused(next)
}

// 题目切换快捷键：↑/↓ 与 PageUp/PageDown；输入框、下拉浮层内不响应。
function questionKeyEditable(target: EventTarget | null): boolean {
  return target instanceof HTMLElement
    && target.closest(
      'input, textarea, select, [contenteditable]:not([contenteditable="false"]),'
      + ' [role="combobox"], .t-popup, .question-answer-dialog, .question-image-dialog',
    ) !== null
}

function onQuestionKeydown(event: KeyboardEvent): void {
  if (
    event.key !== 'ArrowUp' && event.key !== 'ArrowDown'
    && event.key !== 'PageUp' && event.key !== 'PageDown'
  ) return
  if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  if (!(event.target instanceof Element) || !event.target.closest('.results-drawer:not(.is-report)')
    || document.querySelector('.app-dialog[data-state="open"]')) return
  if (questionKeyEditable(event.target)) return
  const next = props.items[selectedIndex.value + (
    event.key === 'ArrowUp' || event.key === 'PageUp' ? -1 : 1
  )]
  if (!next) return
  event.preventDefault()
  selectItemFocused(next)
}

onMounted(() => window.addEventListener('keydown', onQuestionKeydown))
onBeforeUnmount(() => {
  selectionVersion += 1
  reviewContextRequest += 1
  window.removeEventListener('keydown', onQuestionKeydown)
})

watch(
  [() => props.results, () => props.sessionId, selectedItemKey, () => props.student.student_id],
  () => {
    reviewContextRequest += 1
    activeReviewRead = null
    submitFailed.value = ''
    if (selectedItem.value === null) {
      deduction.value = { key: null, state: 'idle', text: null }
      reviewContext.value = {
        key: null, state: 'idle', item: null, rubric: null, rubricFailed: false,
      }
      return
    }
    void readReviewSelection()
  },
)

watch(() => props.student.student_id, () => {
  if (props.imported) loadWorkspace()
  page.value = 'front'
  scale.value = 1
  showQuestion()
  const first = props.items[0]
  if (first) selectItem(first)
  else selectedItemKey.value = null
  deduction.value = { key: null, state: 'idle', text: null }
  submitFailed.value = ''
  failedCropUrl.value = null
  failedPageUrls.value = new Set()
})

watch(() => props.assignmentRevision, () => {
  if (props.imported) loadWorkspace()
})

watch(() => props.initialItemKey, (key) => {
  const item = key == null ? props.items[0] : props.items.find(entry => entry.review_item_id === key)
  if (!item) return
  if (props.startOnPage) {
    selectItem(item)
    view.value = 'page'
  } else selectItemFocused(item)
}, { immediate: true, flush: 'post' })

// 题框异步读回后，再定位到目标题所在的正面或反面。
watch(markByItem, () => {
  if (selectedItem.value && activeStepKey.value === null) selectItem(selectedItem.value)
}, { flush: 'post' })

watch(pageStepMarks, () => {
  if (!showQuestionView.value) scrollToSelectedMark()
}, { flush: 'post' })
</script>

<template>
  <div class="paper-wrap">
  <div class="paper-panel">
    <div class="paper-viewer">
      <div class="paper-viewer__toolbar">
        <div class="paper-viewer__pages" role="group" aria-label="卷面">
          <button v-if="showQuestionView || hasFocusCrop" type="button" :class="{ 'is-active': showQuestionView }"
            :aria-pressed="showQuestionView" @click="showQuestion">本题</button>
          <button type="button" :class="{ 'is-active': !showQuestionView && page === 'front' }"
            :aria-pressed="!showQuestionView && page === 'front'" @click="openPage('front')">{{ pageLabel('front', '正面') }}</button>
          <button type="button" :class="{ 'is-active': !showQuestionView && page === 'back' }"
            :aria-pressed="!showQuestionView && page === 'back'" @click="openPage('back')">{{ pageLabel('back', '反面') }}</button>
        </div>
        <div class="paper-viewer__zoom" role="group" aria-label="缩放">
          <button v-if="!imported && (panelStepMarks.some(mark => mark.box) || blank || pageAnswerMarks.some(mark => mark.tone !== 'neutral'))"
            type="button" :aria-pressed="marksVisible" @click="marksVisible = !marksVisible">
            {{ marksVisible ? '隐藏标记' : '显示标记' }}
          </button>
          <button type="button" title="缩小" aria-label="缩小" :disabled="scale <= 1"
            @click="scale = Math.max(1, scale - 0.25)"><Minus :size="14" /></button>
          <button type="button" title="适应宽度" aria-label="适应宽度" @click="scale = 1"><output>{{ Math.round(scale * 100) }}%</output></button>
          <button type="button" title="放大" aria-label="放大" :disabled="scale >= 3"
            @click="scale = Math.min(3, scale + 0.25)"><Plus :size="14" /></button>
        </div>
        <p v-if="!showQuestionView && imported" class="paper-viewer__legend">
          <i class="is-full"></i>满分
          <i class="is-partial"></i>部分得分
          <i class="is-zero"></i>0 分
          <i class="is-pending"></i>未出分
          <b class="paper-mark__review">待复核</b>
        </p>
      </div>
      <div ref="paperScroll" class="paper-viewer__scroll">
        <template v-if="showQuestionView">
          <PaperQuestionFocus
            v-if="selectedReviewItem"
            :item="selectedReviewItem"
            :rubric="reviewContext.rubric"
            :step-marks="panelStepMarks"
            :marks-visible="marksVisible"
            :scale="scale"
            @crop-error="failedCropUrl = focusCropUrl"
          />
          <p v-else class="paper-panel__note">正在读取本题…</p>
        </template>
        <template v-else>
          <div
            v-if="imageAvailable"
            class="paper-viewer__image"
            :style="{ width: `${scale * 100}%` }"
          >
            <img
              :key="pageUrl ?? undefined"
              ref="paperImage"
              :src="pageUrl ?? undefined"
              :alt="`原卷${page === 'front' ? '正面' : '反面'}`"
              @load="scrollToSelectedMark"
              @error="onPageImageError"
            >
            <PaperMarksLayer
              v-if="imported"
              :marks="importedMarksOnPage"
              :selected-item-key="selectedItemKey"
              @select-item="selectItemFocused"
            />
            <StepMarksLayer v-else-if="marksVisible && (pageStepMarks.length || pageAnswerMarks.length)"
              :marks="pageStepMarks" :answers="pageAnswerMarks" />
          </div>
          <StatePanel v-else-if="imported && workspaceState === 'loading'" compact kind="loading" title="正在读取答题卡" />
          <StatePanel v-else-if="imported && workspaceState === 'error'" compact kind="error" title="答题卡暂时无法读取"
            retry-label="重新读取" @retry="loadWorkspace" />
          <StatePanel v-else-if="pageUrl && failedPageUrls.has(pageUrl)" compact kind="error"
            :title="imported ? '答题卡图片暂时无法读取' : '原卷页暂时无法读取'"
            :description="imported ? undefined : '原卷清理后只保留分数和作答记录。'"
            retry-label="重新读取" @retry="pageUrl && failedPageUrls.delete(pageUrl)" />
          <StatePanel v-else compact kind="empty" :title="imported ? '未找到这一面的答题卡' : '没有可显示的原卷页'"
            :description="imported ? '请到「导入成绩」核对学生归卷，以及文件名中的（1）正面、（2）反面标记。' : '原卷清理后只保留分数和作答记录。'" />
        </template>
      </div>
      <StepMarkRail v-if="!imported && marksVisible" :blanks="blank ? [blank] : []" />
      <div v-if="selectedItem" class="paper-viewer__hint">
        <span>{{ shortQuestionId(selectedItem.question_id) }} · ↑ / ↓ 切换题目</span>
        <AppButton v-if="showQuestionView" variant="ghost" size="small" @click="showFullPage">看整页</AppButton>
        <AppButton v-else-if="hasFocusCrop" variant="ghost" size="small" @click="showQuestion">回到本题</AppButton>
      </div>
    </div>
    <aside ref="paperList" class="paper-list" aria-label="评分详情与各题得分">
      <template v-if="selectedItem">
        <div class="paper-focus">
          <strong>{{ shortQuestionId(selectedItem.question_id) }}</strong>
          <AppIconButton label="上一题" :icon="ChevronLeft" size="small" variant="secondary" :disabled="!hasPrevItem" @click="stepSelectedItem(-1)" />
          <AppIconButton label="下一题" :icon="ChevronRight" size="small" variant="secondary" :disabled="!hasNextItem" @click="stepSelectedItem(1)" />
          <AppButton size="small" variant="ghost" @click="showGrid"><Grid2x2 :size="14" />各题得分</AppButton>
        </div>
        <div class="paper-score">
          <div><strong>{{ formatScore(resolvedItemScore(selectedItem)) }}</strong> / {{ formatScore(selectedItem.max_score) }} 分</div>
          <span class="results-status" :data-status="selectedItem.score_status">
            {{ blank ? '未作答' : scoreStatusLabel(selectedItem.score_status) }}
          </span>
          <span v-if="hasUnsavedDraft(selectedItem)" class="paper-list__tag">未保存</span>
          <span v-if="selectedItem.combined_group" class="paper-list__tag">合并给分</span>
          <span v-if="unexpectedIds.has(selectedItem.question_id)" class="paper-list__tag">意外失分</span>
          <span v-if="imported && marks.length && !markByItem.has(selectedItem.review_item_id)" class="paper-list__tag is-muted">卷面未框选</span>
        </div>
        <div :key="selectedItem.review_item_id" class="paper-list__detail">
            <h4 class="paper-section-title">评分详情</h4>
            <StepNotes v-if="attentionSteps.length" class="paper-steps" :marks="attentionSteps" scores />
            <p v-if="summaryReason"><QuestionHtmlBlock :text="summaryReason" inline wrap typeset-text /></p>
            <p v-if="!imported && recognizedAnswer" class="paper-list__answer">
              <strong>AI 识别作答</strong>
              <QuestionHtmlBlock :text="recognizedAnswer" inline wrap typeset-text />
            </p>
            <p v-if="selectedReviewItem?.metadata.answer_location_pending === true" class="paper-list__muted">作答位置待核对</p>
            <p v-if="reviewContext.state !== 'ready'" class="paper-list__muted">
              正在读取评分标准…
            </p>
            <template v-else>
              <StatePanel v-if="reviewContext.rubricFailed" compact kind="error" title="评分标准暂时无法读取"
                retry-label="重新读取" @retry="readReviewSelection" />
              <template v-else-if="reviewContext.rubric && rubricParts.length">
                <section
                  v-for="part in rubricParts"
                  :key="part.partId"
                  class="paper-rubric-part"
                >
                  <h4 v-if="rubricParts.length > 1" class="paper-rubric-part__label">
                    {{ part.label || part.partId }}
                  </h4>
                  <div v-if="part.reference.standard_answer || dedupedAnswers(part.reference).length" class="paper-reference">
                    <strong>参考解答</strong>
                    <QuestionAnswerPreview
                    label="参考解答" :title="`${selectedItem.question_id} · 参考解答`">
                    <dl class="paper-rubric-fields">
                      <template v-if="part.reference.standard_answer">
                        <dt>{{ part.points.some((entry) => entry.point.answer_kind === 'conditions') ? '参考解答与示例答案' : '参考解答' }}</dt>
                        <dd>
                          <QuestionHtmlBlock :text="part.reference.standard_answer" typeset-text />
                        </dd>
                      </template>
                      <template v-if="dedupedAnswers(part.reference).length">
                        <dt>等价答案</dt>
                        <dd>
                          <QuestionHtmlBlock :text="dedupedAnswers(part.reference).join('；')" typeset-text />
                        </dd>
                      </template>
                    </dl>
                    </QuestionAnswerPreview>
                    <QuestionHtmlBlock class="paper-reference__text" :text="part.reference.standard_answer || dedupedAnswers(part.reference)[0] || ''" typeset-text />
                  </div>
                  <div
                    v-for="entry in part.points"
                    :key="`${entry.point.part_id}:${entry.point.step_id}`"
                    class="paper-rubric-point"
                    :class="{ 'is-linked': markFor(entry.point)?.key === activeStepKey, 'has-mark': !!markFor(entry.point) }"
                    @mouseenter="hover(markFor(entry.point)?.key ?? null)" @mouseleave="hover(null)"
                    @click="onPointClick(entry.point, $event)"
                  >
                    <div class="paper-rubric-point__row">
                      <span class="paper-rubric-point__goal">
                        {{ stepNumber(entry.index) }}
                        <QuestionHtmlBlock
                          :text="entry.point.core_goal || entry.point.part_label"
                          inline wrap
                          typeset-text
                        />
                        <i v-if="pointTag(entry.point).red" class="paper-list__red-tag">{{ pointTag(entry.point).label }}</i>
                      </span>
                      <span
                        v-if="currentDraft?.stepScores && pointStep(entry.point)"
                        class="paper-rubric-point__input"
                      >
                        <input
                          :value="pointStep(entry.point)!.scoreText"
                          type="text"
                          inputmode="numeric"
                          :aria-label="`第${entry.index + 1}步给分，满分${formatScore(entry.point.score)}`"
                          :disabled="submitting"
                          @input="updatePointScore(entry.point, $event)"
                          @keydown.enter.prevent="submitReviewContext"
                          @focus="selectScore"
                          @click="selectScore"
                        >
                        <i>/ {{ formatScore(entry.point.score) }}</i>
                      </span>
                      <span v-else-if="!imported" class="paper-rubric-point__max">{{ formatScore(entry.point.score) }} 分</span>
                    </div>
                    <p
                      v-if="pointStep(entry.point)?.recheck"
                      class="paper-list__warning paper-rubric-point__recheck"
                    >{{ pointStep(entry.point)!.recheck }}</p>
                    <ReviewStepRecord v-if="currentDraft?.stepScores && reviewContext.item && pointStep(entry.point)"
                      :item="reviewContext.item" :draft="currentDraft" :index="entry.index" :disabled="submitting" impact-only
                      :process-required="entry.point.process_required === true" />
                    <details
                      v-if="entry.point.required_elements.length || entry.point.deduction_rules.length"
                      class="paper-rubric-details"
                    >
                      <summary>{{ imported ? '判定要点' : '评分要点' }}</summary>
                      <dl class="paper-rubric-fields">
                        <template v-if="entry.point.required_elements.length">
                          <dt>{{ entry.point.answer_kind === 'conditions' ? '判对条件' : '得分条件' }}</dt>
                          <dd>
                            <QuestionHtmlBlock :text="entry.point.required_elements.join('；')" typeset-text />
                          </dd>
                        </template>
                        <template v-if="entry.point.deduction_rules.length">
                          <dt>扣分例外</dt>
                          <dd>
                            <QuestionHtmlBlock :text="entry.point.deduction_rules.join('；')" typeset-text />
                          </dd>
                        </template>
                      </dl>
                    </details>
                  </div>
                </section>
              </template>
              <p
                v-else-if="!reviewContext.rubric"
                class="paper-list__muted"
              >当前题没有可展示的评分标准</p>
            </template>
            <template v-if="currentDraft">
              <p v-if="currentDraft.stepNotice" class="paper-list__warning">{{ currentDraft.stepNotice }}</p>
              <p v-if="currentDraft.stepScores" class="paper-list__total">
                合计 {{ currentDraft.scoreText || '—' }} / {{ formatScore(selectedItem.max_score) }}
              </p>
              <p v-else class="paper-list__total">
                <input
                  :value="currentDraft.scoreText"
                  type="text"
                  inputmode="numeric"
                  aria-label="教师最终分"
                  :aria-invalid="draftIssue !== null ? 'true' : 'false'"
                  :disabled="submitting"
                  @input="updateTotalScore"
                  @keydown.enter.prevent="submitReviewContext"
                  @focus="selectScore"
                  @click="selectScore"
                >
                <span>/ {{ formatScore(selectedItem.max_score) }} 分</span>
              </p>
              <p v-if="draftIssue" class="paper-list__warning">{{ draftIssue }}</p>
              <p v-if="submitFailed === 'conflict'" class="paper-list__warning" role="alert">
                这道题已在别处更新，草稿已保留。
              </p>
              <p v-else-if="submitFailed === 'error'" class="paper-list__warning" role="alert">
                保存失败，草稿已保留，请重试。
              </p>
              <div class="paper-list__actions">
                <AppButton
                  v-if="saveVisible"
                  variant="primary"
                  size="small"
                  :disabled="saveDisabled"
                  :loading="submitting"
                  loading-label="正在保存评分"
                  @click="submitReviewContext"
                >{{ currentDraft.dirty ? '保存' : '确认原分' }}</AppButton>
                <AppButton
                  v-if="currentDraft.dirty"
                  variant="ghost"
                  size="small"
                  :disabled="submitting"
                  @click="resetDraft"
                >撤销修改</AppButton>
                <AppButton class="is-danger"
                  v-if="submitFailed === 'conflict'"
                  variant="ghost"
                  size="small"
                  @click="discardDraft"
                >放弃草稿并重新读取</AppButton>
              </div>
            </template>
            <AppButton
              variant="secondary"
              size="small"
              @click="emit('review', selectedItem)"
            >去复核页细看</AppButton>
        </div>
      </template>
      <section ref="scoreGrid" class="paper-grid" aria-label="各题得分">
        <div class="paper-focus">
          <strong>各题得分</strong><span>共 {{ items.length }} 项</span>
        </div>
        <ol>
          <li v-for="item in items" :key="item.review_item_id">
            <button type="button" class="paper-list__row" :style="itemHeatStyle(item)"
              :class="{ 'is-linked': highlightedItemKeys.has(item.review_item_id) }"
              :data-status="item.score_status" :data-score-state="itemMarkState(item)"
              :aria-pressed="selectedItemKey === item.review_item_id" :title="scoreHint(item)" :aria-label="scoreHint(item)"
              @click="selectItemFocused(item)">
              <span>{{ shortQuestionId(item.question_id) }}</span>
              <b>{{ formatScore(resolvedItemScore(item)) }}</b>
              <Check v-if="item.score_status === 'teacher_final' && !imported" :size="11" aria-hidden="true" />
              <small v-if="hasUnsavedDraft(item)">未保存</small>
              <small v-else-if="item.score_status === 'ai_review'">待复核</small>
              <small v-else-if="item.score_status === 'failed' || item.score_status === 'ungraded'">{{ scoreStatusLabel(item.score_status) }}</small>
              <small v-else-if="unexpectedIds.has(item.question_id)">意外失分</small>
              <small v-else-if="item.combined_group">合并给分</small>
              <small v-else-if="imported && marks.length && !markByItem.has(item.review_item_id)">未框选</small>
            </button>
          </li>
        </ol>
      </section>
    </aside>
  </div>
  </div>
</template>

<style scoped>
.paper-wrap {
  container-type: inline-size;
  display: grid;
  grid-template-rows: minmax(0, 1fr);
  height: 100%;
  min-height: 0;
}

.paper-panel {
  display: grid;
  grid-template-columns: minmax(0, 1fr) clamp(320px, 35cqw, 400px);
  grid-template-rows: minmax(0, 1fr);
  min-height: 0;
  gap: var(--space-4);
  overflow: hidden;
}

.paper-viewer {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.paper-viewer__toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2) var(--space-3);
  padding: var(--space-2) 0;
}

.paper-viewer__pages,
.paper-viewer__zoom {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border: var(--border-width) solid var(--border);
  border-radius: var(--radius-control);
  background: var(--muted);
}

.paper-viewer__pages button,
.paper-viewer__zoom button {
  min-height: var(--control-height-small);
  padding: 0 var(--space-2);
  border: 0;
  border-radius: calc(var(--radius-control) - 2px);
  background: transparent;
  color: var(--muted-foreground);
  font-size: var(--font-size-dense);
  cursor: pointer;
}

.paper-viewer__pages button.is-active {
  background: var(--card);
  color: var(--foreground);
  box-shadow: var(--shadow-subtle);
}

.paper-viewer__zoom { margin-left:auto; background:transparent; }
.paper-viewer__zoom button { display:inline-flex; align-items:center; justify-content:center; }
.paper-viewer__zoom button:disabled { opacity:0.4; cursor:default; }
.paper-viewer__toolbar button:hover:not(:disabled) { color:var(--color-accent); background:var(--color-accent-subtle); }
.paper-viewer__hint {
  display:flex;
  align-items:center;
  justify-content:space-between;
  margin-top:var(--space-2);
  color:var(--muted-foreground);
  font-size:var(--font-size-caption);
}
.paper-section-title, .paper-reference strong {
  font-weight:var(--font-weight-semibold);
  color:var(--foreground);
  font-size:var(--font-size-dense);
}
.paper-section-title { margin:0 0 var(--space-2); }
.paper-reference {
  display:grid;
  grid-template-columns:1fr auto;
  align-items:center;
  padding:var(--space-1) var(--space-3) var(--space-2);
  border-radius:var(--radius-control);
  background:var(--color-bg-subtle);
}
.paper-reference__text { grid-column:1/-1; min-width:0; max-height:5.4em; overflow:auto; scrollbar-width:thin; font-size:var(--font-size-dense); }
.paper-viewer__zoom output {
  padding-inline: var(--space-1);
  color: var(--muted-foreground);
  font-size: var(--font-size-caption);
  font-variant-numeric: tabular-nums;
}

.paper-viewer__legend {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-1) var(--space-2);
  margin: 0;
  color: var(--muted-foreground);
  font-size: var(--font-size-caption);
}

.paper-viewer__legend i {
  display: inline-block;
  width: 10px;
  height: 10px;
  margin-inline-start: var(--space-1);
  border-radius: 2px;
}

.paper-viewer__legend i.is-full {
  background: var(--color-success);
}

.paper-viewer__legend i.is-partial {
  background: var(--color-warning);
}

.paper-viewer__legend i.is-zero {
  background: var(--color-danger);
}

.paper-viewer__legend i.is-pending {
  border: 1.5px dashed var(--muted-foreground);
}

.paper-viewer__scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
  border: var(--border-width) solid var(--border);
  border-radius: var(--radius-control);
  background: var(--muted);
}

.paper-viewer__image {
  position: relative;
  min-width: 100%;
}

.paper-viewer__image img {
  display: block;
  width: 100%;
}

.paper-viewer__legend b.paper-mark__review {
  display: inline-block;
  padding: 0 4px;
  border-radius: 3px;
  background: var(--color-warning);
  color: var(--card);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-medium);
}

.paper-panel__note {
  margin: var(--space-3);
  color: var(--muted-foreground);
  font-size: var(--font-size-dense);
}

.paper-list {
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  scroll-padding-top: 44px;
  scrollbar-width: thin;
  border-left: 1px solid var(--border);
  padding: var(--space-1) var(--space-3) var(--space-3) var(--space-4);
}
.paper-focus, .paper-score {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}
.paper-focus { margin: var(--space-1) 0 var(--space-2); }
.paper-list > .paper-focus {
  position:sticky; top:calc(-1 * var(--space-1)); z-index:2;
  background:var(--card); padding-block:var(--space-1);
}
.paper-focus strong { font-size: var(--font-size-body); overflow-wrap: anywhere; }
.paper-focus > :last-child { margin-left:auto; }
.paper-focus > :last-child svg { margin-right:var(--space-1); }
.paper-focus span, .paper-score { font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.paper-score { margin-bottom: var(--space-3); font-variant-numeric: tabular-nums; }
.paper-score > div { margin-right: auto; }
.paper-score strong { color:var(--foreground); font-size: 26px; line-height:1.25; }
.paper-grid { padding-top:var(--space-3); border-top:1px solid var(--border); }
.paper-grid ol {
  display:grid;
  grid-template-columns:repeat(4,minmax(0,1fr));
  gap:5px;
  margin:0;
  padding:0;
  list-style:none;
}
.paper-list__row {
  position:relative;
  display:flex;
  flex-direction:column;
  justify-content:center;
  align-items:center;
  gap:2px;
  width:100%;
  height:100%;
  min-height:43px;
  padding:5px 3px;
  border:0;
  background:var(--color-bg-subtle);
  color:var(--foreground);
  font-variant-numeric:tabular-nums;
  font-size:var(--font-size-caption);
  line-height:1.2;
  overflow-wrap:anywhere;
  border-radius:5px;
  cursor:pointer;
}
.paper-list__row span { max-width:100%; }
.paper-list__row b { font-size:var(--font-size-body); }
.paper-list__row small { font-size:var(--yz-small-reading); line-height:1.2; color:var(--color-text-secondary); }
.paper-list__row svg { position:absolute; top:2px; right:2px; color:var(--color-accent); }
.paper-list__row:is(:hover, .is-linked) { box-shadow:inset 0 0 0 1px var(--color-accent); }
.paper-list__row[aria-pressed=true] { box-shadow:inset 0 0 0 2px var(--color-accent); }
.paper-list__row[data-status='ai_review'] small { color:var(--color-warning); }
.paper-list__row[data-status='failed'] small { color:var(--color-danger); }

.paper-list__tag {
  padding: 1px 5px;
  border-radius: 3px;
  background: color-mix(in srgb, var(--color-warning) 20%, transparent);
  color: var(--foreground);
  font-size: var(--font-size-caption);
}

.paper-list__tag.is-muted {
  background: none;
  color: var(--muted-foreground);
}

.paper-list__detail {
  padding-bottom: var(--space-4);
  overflow-wrap: anywhere;
}

.paper-list__detail p {
  margin: 0 0 var(--space-2);
  font-size: var(--font-size-dense);
  white-space: pre-wrap;
}

.paper-list__answer {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  overflow-wrap: anywhere;
}

.paper-list__answer > strong {
  flex: none;
}

.paper-steps {
  margin-bottom: var(--space-2);
}

.paper-rubric-point.has-mark .paper-rubric-point__goal { cursor: pointer; }
.paper-rubric-point.is-linked { box-shadow: inset 3px 0 0 var(--primary); background: var(--muted); }
.paper-list__answer :deep(.question-html) { min-width: 0; }

.paper-list__muted {
  color: var(--muted-foreground);
}

.paper-list__warning {
  color: var(--color-warning);
}

.paper-list__red-tag {
  display: inline-block;
  margin-inline-start: var(--space-1);
  padding: 0 4px;
  border: 1px solid var(--color-danger);
  border-radius: 4px;
  background: var(--color-danger-subtle);
  color: var(--color-danger);
  font-size: var(--font-size-caption);
  font-style: normal;
  line-height: 15px;
  white-space: nowrap;
}

.paper-rubric-part {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--space-1);
  margin-bottom: var(--space-2);
}

.paper-rubric-part__label {
  margin: 0;
  font-size: var(--font-size-dense);
  font-weight: var(--font-weight-semibold);
}

.paper-rubric-details > summary {
  color: var(--muted-foreground);
  font-size: var(--font-size-caption);
  cursor: pointer;
}

.paper-rubric-fields {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: var(--space-1) var(--space-2);
  margin: var(--space-1) 0 var(--space-2);
  font-size: var(--font-size-dense);
}

.paper-rubric-fields dt {
  color: var(--muted-foreground);
}

.paper-rubric-fields dd {
  margin: 0;
  min-width: 0;
}

.paper-rubric-point {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 2px;
}

.paper-rubric-point__row {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  font-size: var(--font-size-dense);
}

.paper-rubric-point__goal {
  flex: 1;
  min-width: 0;
}

.paper-rubric-point__max,
.paper-rubric-point__input {
  flex: none;
  color: var(--muted-foreground);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.paper-rubric-point__input i {
  font-style: normal;
}

.paper-list__detail input {
  width: 3em;
  min-height: var(--control-height-small);
  padding: 0 var(--space-1);
  border: var(--border-width) solid var(--border);
  border-radius: var(--radius-control);
  background: var(--card);
  color: var(--foreground);
  font-size: var(--font-size-dense);
  font-variant-numeric: tabular-nums;
  text-align: center;
}

.paper-rubric-point__recheck {
  margin: 0;
}
.paper-rubric-point :deep(.review-step-record__note) { display: grid; gap: var(--space-2); font-size: var(--font-size-caption); }
.paper-rubric-point :deep(.review-step-record__text) { margin: var(--space-1) 0; font-size: var(--font-size-caption); color: var(--color-text-secondary); }

.paper-list__total {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  font-variant-numeric: tabular-nums;
}

.paper-list__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}

@container (max-width: 760px) {
  .paper-panel {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(0, 3fr) minmax(0, 2fr);
  }
}
</style>

