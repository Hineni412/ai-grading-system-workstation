<script setup lang="ts">
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { importCards, type ImportCardPage } from '../../api/score-import'
import type {
  ResultsCenterItem,
  ResultsCenterResponse,
  ResultsCenterStudent,
} from '../../api/results-center'
import {
  fetchCropLayout,
  type CropLayoutSegment,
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
import StepMarksLayer from './StepMarksLayer.vue'
import {
  answerMarksFor,
  buildStepMarks,
  circledStep,
  hasAnswerLocation,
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
const activeStepKey = ref<string | null>(null)
const paperScroll = ref<HTMLDivElement | null>(null)
const paperImage = ref<HTMLImageElement | null>(null)
const paperList = ref<HTMLOListElement | null>(null)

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
const unlocatedCount = computed(() => attentionSteps.value.filter(mark => !mark.box).length)
const attentionDetails = computed(() => attentionSteps.value.flatMap(mark => {
  const text = mark.fullText || mark.brief
  const note = text === deductionText.value || text === `作答 ${recognizedAnswer.value}` ? '' : text
  return mark.box || note || mark.teacherOverride ? [{ mark, note }] : []
}))
const pageStepMarks = computed(() => panelStepMarks.value.filter((mark) => mark.box?.page === page.value))
const activePageStep = computed(() => pageStepMarks.value.find(mark => mark.key === activeStepKey.value))
const answerLayout = ref<CropLayoutSegment[] | null>(null)
const answerOnPage = computed(() => {
  const item = selectedReviewItem.value
  if (!item) return null
  const rubric = reviewContext.value.rubric
  return answerMarksFor(item, rubric, null, page.value)[0]
    ?? answerMarksFor(item, rubric, null, page.value === 'front' ? 'back' : 'front')[0]
    ?? null
})
const answerLayoutUrl = computed(() => {
  const item = selectedReviewItem.value
  return view.value === 'page' && !props.imported && item && !answerOnPage.value
    && hasAnswerLocation(item, reviewContext.value.rubric) ? item.media.crop_layout_url : null
})
const pageAnswerMarks = computed(() => selectedReviewItem.value
  ? answerMarksFor(selectedReviewItem.value, reviewContext.value.rubric, answerLayout.value, page.value)
  : [])
watch(answerLayoutUrl, async (url, _, onCleanup) => {
  answerLayout.value = null
  if (!url) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  const layout = await fetchCropLayout(url, controller.signal).catch(() => null)
  if (controller.signal.aborted) return
  answerLayout.value = layout
  void nextTick(scrollToSelectedMark)
})

const importedMarksOnPage = computed(() => props.imported
  ? marks.value.filter((mark) => mark.page === page.value)
  : [])

// 左侧「本题」视图：选中题有裁剪图时默认展示；整页视图由「看整页」显式进入。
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
const focusScoreText = computed(() => {
  const item = selectedItem.value
  if (item === null) return ''
  const score = resolvedItemScore(item)
  return score === null ? '未出分' : `得分 ${formatScore(score)}/${formatScore(item.max_score)}`
})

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

defineExpose({ readReviewSelection, selectedItemKey })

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
  paperList.value?.querySelector<HTMLElement>('[aria-expanded="true"]')
    ?.scrollIntoView?.({ block: 'start' })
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
  const lossBox = attentionSteps.value.find(mark => mark.box)?.box
  const firstBox = panelStepMarks.value.find(mark => mark.box)?.box
  if (lossBox && !pageStepMarks.value.some(mark => mark.tone !== 'success')) page.value = lossBox.page
  else if (firstBox && pageStepMarks.value.length === 0) page.value = firstBox.page
  else if (!firstBox && answerOnPage.value) page.value = answerOnPage.value.box.page
  view.value = 'page'
  void nextTick(scrollToSelectedMark)
}

function showStepOnPage(mark: StepMark): void {
  if (!mark.box) return
  activeStepKey.value = mark.key
  page.value = mark.box.page
  view.value = 'page'
  void nextTick(scrollToSelectedMark)
}

function showQuestion(): void {
  activeStepKey.value = null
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
  if (!(event.target instanceof Element) || !event.target.closest('.results-drawer')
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
  const item = props.items.find((entry) => entry.review_item_id === key)
  if (item) {
    selectItemFocused(item)
  } else if (key == null && props.items.length > 0) {
    selectItemFocused(props.items[0]!)
  }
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
        <div
          v-if="showQuestionView"
          class="paper-viewer__nav"
          role="group"
          aria-label="题目切换"
        >
          <button
            type="button"
            :disabled="!hasPrevItem"
            @click="stepSelectedItem(-1)"
          >← 上一题</button>
          <span class="paper-viewer__pos">
            {{ selectedItem ? `${selectedItem.question_id} ${focusScoreText}` : '' }}
          </span>
          <button
            type="button"
            :disabled="!hasNextItem"
            @click="stepSelectedItem(1)"
          >下一题 →</button>
          <button type="button" @click="showFullPage">看整页</button>
        </div>
        <template v-else>
          <div v-if="hasFocusCrop" class="paper-viewer__pages" role="group" aria-label="返回本题">
            <button type="button" @click="showQuestion">回到本题</button>
          </div>
          <div class="paper-viewer__pages" role="group" aria-label="卷面">
            <button
              type="button"
              :class="{ 'is-active': page === 'front' }"
              :aria-pressed="page === 'front'"
              @click="page = 'front'"
            >{{ pageLabel('front', '正面') }}</button>
            <button
              type="button"
              :class="{ 'is-active': page === 'back' }"
              :aria-pressed="page === 'back'"
              @click="page = 'back'"
            >{{ pageLabel('back', '反面') }}</button>
          </div>
        </template>
        <div class="paper-viewer__zoom" role="group" aria-label="缩放">
          <button type="button" @click="scale = 1">适应宽度</button>
          <button
            type="button"
            :disabled="scale <= 1"
            @click="scale = Math.max(1, scale - 0.25)"
          >缩小</button>
          <button
            type="button"
            :disabled="scale >= 3"
            @click="scale = Math.min(3, scale + 0.25)"
          >放大</button>
          <output>{{ Math.round(scale * 100) }}%</output>
        </div>
        <p v-if="!imported && (showQuestionView ? panelStepMarks.some(mark => mark.box) : pageStepMarks.length)"
          class="paper-viewer__legend" aria-label="批改标记">
          <i class="is-full" aria-hidden="true"></i>达成
          <i class="is-zero" aria-hidden="true"></i>失分
          <i class="is-step-pending" aria-hidden="true"></i>待核
        </p>
        <p v-else-if="showQuestionView || !imported" class="paper-viewer__hint">↑/↓ 切换题目</p>
        <p v-else class="paper-viewer__legend">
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
            <StepMarksLayer v-else-if="pageStepMarks.length || pageAnswerMarks.length" :marks="pageStepMarks"
              :answers="pageAnswerMarks" :active-key="activePageStep?.key" />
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
    </div>
    <ol ref="paperList" class="paper-list">
      <li v-for="item in items" :key="item.review_item_id">
        <button
          type="button"
          class="paper-list__row"
          :class="{ 'is-selected': selectedItemKey === item.review_item_id || highlightedItemKeys.has(item.review_item_id) }"
          :aria-expanded="selectedItemKey === item.review_item_id"
          :data-status="item.score_status"
          :data-score-state="itemMarkState(item)"
          @click="selectItemFocused(item)"
        >
          <span class="paper-list__qid">{{ item.question_id }}</span>
          <span class="paper-list__score">
            <strong>{{ formatScore(resolvedItemScore(item)) }}</strong>
            / {{ formatScore(item.max_score) }}
          </span>
          <span class="results-status" :data-status="item.score_status">
            {{ scoreStatusLabel(item.score_status) }}
          </span>
          <span v-if="hasUnsavedDraft(item)" class="paper-list__tag">未保存</span>
          <span
            v-if="item.combined_group"
            class="paper-list__tag"
            title="这几题合起来给一个总分"
          >合并给分</span>
          <span v-if="unexpectedIds.has(item.question_id)" class="paper-list__tag">
            意外失分
          </span>
          <span
            v-if="imported && marks.length && !markByItem.has(item.review_item_id)"
            class="paper-list__tag is-muted"
          >卷面未框选</span>
        </button>
        <Transition name="fx-disclosure">
          <div
            v-if="selectedItemKey === item.review_item_id"
            class="paper-list__detail"
          >
            <p v-if="deductionText">{{ deductionText }}</p>
            <p v-if="!imported && recognizedAnswer" class="paper-list__answer">
              <strong>AI 识别作答</strong>
              <QuestionHtmlBlock :text="recognizedAnswer" inline typeset-text />
            </p>
            <p v-if="selectedReviewItem?.metadata.answer_location_pending === true" class="paper-list__muted">作答位置待核对</p>
            <section v-if="attentionSteps.length" class="paper-steps" aria-label="失分与待核步骤">
              <h4>失分与待核步骤</h4>
              <p v-if="unlocatedCount" class="paper-steps__state">{{ unlocatedCount }} 个评分步骤未定位笔迹</p>
              <ul v-if="attentionDetails.length">
                <li v-for="{ mark, note } in attentionDetails" :key="mark.key" :data-tone="mark.tone">
                  <div class="paper-steps__line">
                    <strong>{{ circledStep(mark.index) }} {{ formatScore(mark.displayScore) }}<template v-if="mark.maxScore > 0"> / {{ formatScore(mark.maxScore) }}</template> 分</strong>
                    <span v-if="mark.tone === 'warning'" class="paper-steps__state">待核</span>
                    <span v-if="mark.teacherOverride" class="paper-steps__state">教师给分</span>
                    <AppButton v-if="mark.box && originalPageUrl(mark.box.page)" variant="ghost" size="small"
                      :aria-label="`定位第${mark.index}步笔迹`" @click="showStepOnPage(mark)">原卷定位</AppButton>
                    <span v-else-if="mark.box" class="paper-steps__state">原卷不可用</span>
                  </div>
                  <QuestionHtmlBlock v-if="!mark.teacherOverride && note" :text="note" inline typeset-text />
                </li>
              </ul>
            </section>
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
                  <QuestionAnswerPreview v-if="part.reference.standard_answer || dedupedAnswers(part.reference).length"
                    label="参考解答" :title="`${item.question_id} · 参考解答`">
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
                  <div
                    v-for="entry in part.points"
                    :key="`${entry.point.part_id}:${entry.point.step_id}`"
                    class="paper-rubric-point"
                  >
                    <div class="paper-rubric-point__row">
                      <span class="paper-rubric-point__goal">
                        {{ stepNumber(entry.index) }}
                        <QuestionHtmlBlock
                          :text="entry.point.core_goal || entry.point.part_label"
                          inline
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
                合计 {{ currentDraft.scoreText || '—' }} / {{ formatScore(item.max_score) }}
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
                <span>/ {{ formatScore(item.max_score) }} 分</span>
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
              @click="emit('review', item)"
            >去复核页细看</AppButton>
          </div>
        </Transition>
      </li>
    </ol>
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
  grid-template-columns: minmax(0, 1fr) 400px;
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
.paper-viewer__zoom,
.paper-viewer__nav {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border: var(--border-width) solid var(--border);
  border-radius: var(--radius-control);
  background: var(--muted);
}

.paper-viewer__pages button,
.paper-viewer__zoom button,
.paper-viewer__nav button {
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

.paper-viewer__zoom button:disabled,
.paper-viewer__nav button:disabled {
  opacity: 0.5;
  cursor: default;
}

.paper-viewer__nav .paper-viewer__pos {
  padding: 0 var(--space-2);
  color: var(--foreground);
  font-size: var(--font-size-dense);
  font-weight: var(--font-weight-medium);
  white-space: nowrap;
}

.paper-viewer__hint {
  margin: 0;
  color: var(--muted-foreground);
  font-size: var(--font-size-caption);
}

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

.paper-viewer__legend i.is-step-pending {
  border: 1.5px dashed var(--color-warning);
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
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-content: start;
  min-height: 0;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  list-style: none;
}

.paper-list__row {
  --score-color: var(--muted-foreground);
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
  width: 100%;
  min-height: 44px;
  padding: var(--space-2);
  border: 0;
  border-bottom: var(--border-width) solid var(--border);
  border-radius: 0;
  background: color-mix(in srgb, var(--score-color) 5%, var(--card));
  text-align: start;
  cursor: pointer;
}

.paper-list__row[data-score-state='full'] {
  --score-color: var(--color-success);
}

.paper-list__row[data-score-state='partial'] {
  --score-color: var(--color-warning);
}

.paper-list__row[data-score-state='zero'] {
  --score-color: var(--color-danger);
}

.paper-list__row:hover {
  background: color-mix(in srgb, var(--score-color) 10%, var(--card));
}

.paper-list__row[data-status='ai_review'] {
  box-shadow: inset var(--border-selected-width) 0 0 var(--color-warning);
}

.paper-list__row[data-status='failed'] {
  box-shadow: inset var(--border-selected-width) 0 0 var(--destructive);
}

.paper-list__row.is-selected {
  background: var(--accent);
  box-shadow: inset var(--border-selected-width) 0 0 var(--primary);
}

.paper-list__qid {
  min-width: 64px;
  padding: 1px var(--space-1);
  border-radius: var(--radius-control);
  background: color-mix(in srgb, var(--score-color) 12%, var(--card));
  color: color-mix(in srgb, var(--score-color) 85%, var(--foreground));
  font-weight: var(--font-weight-semibold);
}

.paper-list__score {
  color: var(--muted-foreground);
  font-variant-numeric: tabular-nums;
}

.paper-list__score strong {
  color: var(--foreground);
}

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
  padding: var(--space-2) var(--space-3) var(--space-3);
  border-bottom: var(--border-width) solid var(--border);
  background: var(--accent);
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
  margin-bottom: var(--space-3);
  padding-block: var(--space-2);
  border-block: var(--border-width) solid var(--border);
  font-size: var(--font-size-dense);
}

.paper-steps h4 {
  margin: 0 0 var(--space-1);
  font-size: inherit;
  font-weight: var(--font-weight-semibold);
}

.paper-steps ul {
  display: grid;
  gap: var(--space-2);
  margin: 0;
  padding: 0;
  list-style: none;
}

.paper-steps__line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-1) var(--space-2);
  font-variant-numeric: tabular-nums;
}

.paper-steps [data-tone='danger'] strong {
  color: var(--color-danger);
}

.paper-steps [data-tone='warning'] strong {
  color: var(--color-warning);
}

.paper-steps__state {
  color: var(--muted-foreground);
  font-size: var(--font-size-caption);
}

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

.paper-list__detail input:focus-visible {
  outline: var(--border-selected-width) solid var(--primary);
  outline-offset: 1px;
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

