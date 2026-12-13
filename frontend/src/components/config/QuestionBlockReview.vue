<script setup lang="ts">
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import { preferredScrollBehavior, vSelectInput } from '../../lib/utils'
import { Option as TOption } from 'tdesign-vue-next'
import { ChevronDown } from '@lucide/vue'
import { onClickOutside } from '@vueuse/core'
import TSelect from '../design-system/AppSelect.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  QUESTION_TYPES,
  previewConfigMaterials,
  compareWordMaterial,
  type WordMaterialMove,
  type ConfigMaterialPreview,
  type ConfigQuestionPreview,
  type ConfigAmbiguousAssetDecision,
  type ConfigSource,
  type ConfigSourceAsset,
  type ConfigSourceDuplicateItem,
  type QuestionDecision,
  type QuestionType,
} from '../../api/config-workspace'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import DuplicateCompareDialog from './DuplicateCompareDialog.vue'
import ScanQuestionReviewDialog from './ScanQuestionReviewDialog.vue'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import type { ConfigQuestionGenerationState } from '../../api/config-workspace'
import { useConfigQuestionFocus } from '../../composables/useConfigQuestionFocus'
import {
  configAssetPlacement,
  configQuestionPreviewContent,
  configSourceAssets,
  sourceQuestionAssetUrl,
  sourceQuestionBlocks,
} from './config-question-materials'
import {
  BANK_DUPLICATE_KINDS,
  REVIEW_DUPLICATE_KINDS,
  configQuestionFlags,
  configSourceDuplicateTag,
  duplicateDecisionRecorded,
  type ConfigQuestionFlag,
} from './config-question-flags'

const props = withDefaults(defineProps<{
  source: ConfigSource
  expectedQuestionCount?: number
  decisions?: QuestionDecision[]
  assetDecisions?: ConfigAmbiguousAssetDecision[]
  questionStates?: ConfigQuestionGenerationState[]
  duplicates?: ConfigSourceDuplicateItem[]
  duplicatesUnavailable?: boolean
}>(), {
  decisions: () => [],
  assetDecisions: () => [],
  questionStates: () => [],
  duplicates: () => [],
  duplicatesUnavailable: false,
})

const emit = defineEmits<{
  'update:decisions': [decisions: QuestionDecision[]]
  'update:asset-decisions': [decisions: ConfigAmbiguousAssetDecision[]]
  'scan-saved': [source: ConfigSource, questionId: string]
}>()
const scanQuestion = ref<ConfigQuestionPreview | null>(null)
const sourceAssets = computed(() => configSourceAssets(props.source))

const uncertainAssets = computed(() => sourceAssets.value
  .filter((item) => item.assignment_state === 'uncertain'))

function textBlocks(
  question: ConfigQuestionPreview,
  kind: 'question' | 'answer',
): NonNullable<ConfigQuestionPreview['rich_content']>['question_blocks'] {
  return configQuestionPreviewContent(question, kind, []).blocks
}

function assetDecision(candidateId: string): ConfigAmbiguousAssetDecision | undefined {
  return props.assetDecisions.find((item) => item.candidate_id === candidateId)
}

const lastAssetEdit = ref<{ id: string; previous?: ConfigAmbiguousAssetDecision; label: string } | null>(null)

function undoAssetEdit(): void {
  const change = lastAssetEdit.value
  if (!change) return
  const remaining = props.assetDecisions.filter(item => item.candidate_id !== change.id)
  emit('update:asset-decisions', change.previous ? [...remaining, change.previous] : remaining)
  lastAssetEdit.value = null
}

function bindAsset(
  assetId: string,
  questionId: string,
  assetKind: 'question' | 'answer',
): void {
  lastAssetEdit.value = {
    id: assetId, previous: assetDecision(assetId),
    label: `已将图片归到 ${questionId} 的${assetKind === 'answer' ? '答案' : '题面'}。`,
  }
  const retained = props.assetDecisions.filter(
    (item) => item.candidate_id !== assetId,
  )
  emit('update:asset-decisions', [
    ...retained,
    {
      candidate_id: assetId,
      action: 'bind',
      question_id: questionId,
      asset_kind: assetKind,
    },
  ])
}

function ignoreAsset(assetId: string): void {
  const current = assetDecision(assetId)
  lastAssetEdit.value = { id: assetId, previous: current, label: '已忽略这张图片，不会发送给 AI。' }
  emit('update:asset-decisions', [
    ...props.assetDecisions.filter((item) => item.candidate_id !== assetId),
    ...(current?.action === 'ignore'
      ? []
      : [{ candidate_id: assetId, action: 'ignore' as const }]),
  ])
}

function isIgnored(assetId: string): boolean {
  return assetDecision(assetId)?.action === 'ignore'
}

function startAssetDrag(assetId: string, event: DragEvent): void {
  event.dataTransfer?.setData('application/x-config-asset', assetId)
  event.dataTransfer?.setData('text/plain', assetId)
  if (event.dataTransfer) event.dataTransfer.effectAllowed = 'move'
}

function dropCandidate(
  questionId: string,
  assetKind: 'question' | 'answer',
  event: DragEvent,
): void {
  const assetId = event.dataTransfer?.getData('application/x-config-asset')
    || event.dataTransfer?.getData('text/plain')
  if (!assetId) return
  if (!sourceAssets.value.some((item) => item.asset_id === assetId)) return
  bindAsset(assetId, questionId, assetKind)
}

function assetUrl(questionId: string, assetKind: 'question' | 'answer'): string {
  return sourceQuestionAssetUrl(props.source, questionId, assetKind)
}

function placedAssets(questionId: string, assetKind: 'question' | 'answer'): ConfigSourceAsset[] {
  return sourceAssets.value.filter((asset) => {
    const placement = configAssetPlacement(asset, assetDecision(asset.asset_id))
    return placement.questionId === questionId && placement.assetKind === assetKind
  })
}

function previewProps(question: ConfigQuestionPreview, kind: 'question' | 'answer') {
  const urls = placedAssets(question.question_id, kind).filter((asset) => !isIgnored(asset.asset_id))
    .map((asset) => asset.asset_url)
  const { blocks, supplemental } = configQuestionPreviewContent(question, kind, urls)
  return {
    blocks,
    supplementalImageUrls: supplemental,
    fallback: kind === 'question' ? question.question_preview : question.answer_preview,
    imageAlt: kind === 'question' ? '题目配图' : '答案配图',
  }
}

function candidatesBefore(questionId: string): ConfigSourceAsset[] {
  return uncertainAssets.value.filter((item) => (
    item.candidate_question_ids[1] === questionId
    && assetDecision(item.asset_id) === undefined
  ))
}

const ignoredAssets = computed(() => uncertainAssets.value
  .filter((item) => assetDecision(item.asset_id)?.action === 'ignore'))
const ignoredExpanded = ref(false)

function restoreAsset(assetId: string): void {
  lastAssetEdit.value = { id: assetId, previous: assetDecision(assetId), label: '图片已恢复，请核对归属。' }
  emit('update:asset-decisions', props.assetDecisions.filter(
    (item) => item.candidate_id !== assetId,
  ))
}

const statesByQuestion = computed(() => new Map(props.questionStates.map((item) => [item.question_id, item])))

function generationStateOf(questionId: string): ConfigQuestionGenerationState | undefined {
  return statesByQuestion.value.get(questionId)
}

function stateOf(questionId: string): 'pending' | 'running' | 'passed' | 'blocked' | 'failed' | '' {
  return generationStateOf(questionId)?.state ?? ''
}

function answerStatus(question: ConfigQuestionPreview): string {
  if (question.local_answer_trusted) return '已找到本题答案'
  if (question.answer_present) return '识别到答案，完整预览'
  return '未识别到答案，分析时由 AI 生成'
}

const questionTypeLabels: Record<QuestionType, string> = {
  choice: '选择题',
  multi_choice: '多选题',
  fill_blank: '填空题',
  calculation: '计算题',
  proof: '证明题',
  comprehensive: '解答题',
}

function questionTypeLabel(question: ConfigQuestionPreview): string {
  const confirmed = decisionFor(question.question_id)?.question_type
  const type = confirmed ?? generationStateOf(question.question_id)?.question_type ?? question.question_type
  return questionTypeLabels[type as QuestionType] ?? '待分析'
}

function decisionFor(questionId: string): QuestionDecision | undefined {
  return props.decisions.find((item) => item.question_id === questionId)
}

function confirmQuestionType(questionId: string, value: unknown): void {
  const questionType = value as QuestionType | ''
  const current = decisionFor(questionId)
  const retained = props.decisions.filter((item) => item.question_id !== questionId)
  if (!questionType) {
    emit('update:decisions', current
      ? [...retained, { ...current, question_type: undefined }]
      : retained)
    return
  }
  emit('update:decisions', [
    ...retained,
    {
      question_id: questionId,
      excluded: current?.excluded ?? false,
      ...(current ?? {}),
      question_type: questionType,
    },
  ])
}


// 来源被替换（revision 变化）时清空题目决定；首次挂载不清空——store 从
// 持久化索引恢复的决定本就属于当前 revision，挂载时清空会让决定无法跨刷新保留。
watch(() => props.source.source_revision, (revision, previous) => {
  lastAssetEdit.value = null
  activeFilter.value = 'all'
  compareQuestionId.value = null
  if (previous !== undefined && previous !== revision) emit('update:decisions', [])
})

// —— 左侧题目目录 + 右侧整卷连续预览 ——
const { focusedQuestionId, focusRequestToken } = useConfigQuestionFocus()
const selectedQuestionId = ref('')
const activeFilter = ref<'all' | 'attention' | 'failed' | 'bank'>('all')
const listRef = ref<HTMLElement | null>(null)
const streamRef = ref<HTMLElement | null>(null)
const compareQuestionId = ref<string | null>(null)

/** Questions with a visible duplicate tag, in paper order — the dialog's nav list. */
const compareItems = computed(() => (
  props.source.questions.filter((question) => duplicateById.value.has(question.question_id))
))
const compareIndex = computed(() => (
  compareItems.value.findIndex((question) => question.question_id === compareQuestionId.value)
))
const compareQuestion = computed(() => (
  compareItems.value[compareIndex.value] ?? null
))
const compareItem = computed(() => (
  compareQuestionId.value === null
    ? null
    : duplicateById.value.get(compareQuestionId.value) ?? null
))

const duplicateById = computed(() => {
  const map = new Map<string, ConfigSourceDuplicateItem>()
  for (const item of props.duplicates) {
    // same_session 是本卷自身入库的正常回链；variant 按产品要求不展示。
    if (item.kind !== 'same_session' && item.kind !== 'variant'
      && !map.has(item.question_id)) {
      map.set(item.question_id, item)
    }
  }
  return map
})

function duplicateFor(questionId: string): ConfigSourceDuplicateItem | undefined {
  return duplicateById.value.get(questionId)
}

function questionFlags(question: ConfigQuestionPreview) {
  const flags = cardFlags(question)
  const dup = duplicateFor(question.question_id)
  if (dup && REVIEW_DUPLICATE_KINDS.has(dup.kind)
    && !duplicateDecisionRecorded(decisionFor(question.question_id))) {
    const tag = configSourceDuplicateTag(dup)
    if (tag) flags.push(tag)
  }
  return flags
}

/** Show unresolved material and answer warnings before informational tags. */
function questionTags(question: ConfigQuestionPreview): ConfigQuestionFlag[] {
  const dup = duplicateFor(question.question_id)
  const decision = decisionFor(question.question_id)
  const tag = dup && (duplicateDecisionRecorded(decision)
    || !REVIEW_DUPLICATE_KINDS.has(dup.kind))
    ? configSourceDuplicateTag(dup, decision)
    : null
  const flags = questionFlags(question)
  if (question.placement_notes?.length) {
    flags.push({ label: '已调整图表归属', title: question.placement_notes.join(' '), tone: 'info' })
  }
  return tag ? [...flags, tag] : flags
}

/** Card header flags: the duplicate line below carries its own tag. */
function cardFlags(question: ConfigQuestionPreview): ConfigQuestionFlag[] {
  return [...placementFlags(question), ...configQuestionFlags(question, generationStateOf(question.question_id))
    .filter(flag => !flag.title.startsWith('浮动配图归属待核对：') || hasUnresolvedPicture(question.question_id))]
}

function isBankDuplicate(question: ConfigQuestionPreview): boolean {
  const dup = duplicateFor(question.question_id)
  return dup !== undefined && BANK_DUPLICATE_KINDS.has(dup.kind)
}

function openDuplicateCompare(questionId: string): void {
  compareQuestionId.value = questionId
}

function closeDuplicateCompare(): void {
  compareQuestionId.value = null
}

function stepDuplicateCompare(delta: -1 | 1): void {
  const next = compareItems.value[compareIndex.value + delta]
  if (next) compareQuestionId.value = next.question_id
}

function applyDuplicateDecision(decision: QuestionDecision): void {
  const retained = props.decisions.filter(
    (item) => item.question_id !== decision.question_id,
  )
  const current = decisionFor(decision.question_id)
  const base: QuestionDecision = {
    ...(current ?? { question_id: decision.question_id, excluded: false }),
  }
  delete base.bank_match
  delete base.bank_question_id
  delete base.answer_confirmed
  delete base.answer_override
  emit('update:decisions', [...retained, { ...base, ...decision }])
}

function resetDuplicateDecision(questionId: string): void {
  const current = decisionFor(questionId)
  const retained = props.decisions.filter(
    (item) => item.question_id !== questionId,
  )
  if (!current) {
    if (props.decisions.length !== retained.length) emit('update:decisions', retained)
    return
  }
  const next: QuestionDecision = {
    question_id: questionId,
    excluded: current.excluded,
  }
  if (current.question_type !== undefined) next.question_type = current.question_type
  emit('update:decisions', [
    ...retained,
    ...(current.excluded || next.question_type !== undefined ? [next] : []),
  ])
}

function needsAttention(question: ConfigQuestionPreview): boolean {
  return questionFlags(question).length > 0
}

function isFailedState(question: ConfigQuestionPreview): boolean {
  return ['blocked', 'failed'].includes(stateOf(question.question_id))
}

const attentionCount = computed(() =>
  props.source.questions.filter(needsAttention).length)
const failedCount = computed(() =>
  props.source.questions.filter(isFailedState).length)
const bankCount = computed(() =>
  props.source.questions.filter(isBankDuplicate).length)

const visibleQuestions = computed(() => props.source.questions.filter((question) => {
  if (activeFilter.value === 'attention') return needsAttention(question)
  if (activeFilter.value === 'failed') return isFailedState(question)
  if (activeFilter.value === 'bank') return isBankDuplicate(question)
  return true
}))

watch(visibleQuestions, (questions) => {
  if (!questions.length || questions.some(question => question.question_id === selectedQuestionId.value)) return
  selectedQuestionId.value = questions[0]?.question_id ?? ''
}, { immediate: true })

function showAllQuestions(): void {
  activeFilter.value = 'all'
  void nextTick(() => focusRow(selectedQuestionId.value))
}

async function focusUnassignedAsset(): Promise<void> {
  activeFilter.value = 'all'
  await nextTick()
  const target = streamRef.value?.querySelector<HTMLButtonElement>('.question-review__asset-between--stream button')
  if (!target) return
  trackStream = false
  target.focus({ preventScroll: true })
  target.scrollIntoView({ block: 'center', behavior: 'instant' })
}

defineExpose({ focusUnassignedAsset })

function focusRow(id: string): void {
  const rows = listRef.value?.querySelectorAll<HTMLElement>('[data-question-row]') ?? []
  const row = Array.from(rows).find(element => element.dataset.questionRow === id)
  row?.querySelector('button')?.focus({ preventScroll: true })
}

function scrollRowIntoView(questionId: string): void {
  const list = listRef.value
  if (!list) return
  const rows = list.querySelectorAll<HTMLElement>('[data-question-row]')
  for (const row of rows) {
    if (row.getAttribute('data-question-row') === questionId) {
      const bounds = list.getBoundingClientRect()
      const rect = row.getBoundingClientRect()
      if (rect.top < bounds.top) list.scrollTop += rect.top - bounds.top
      else if (rect.bottom > bounds.bottom) list.scrollTop += rect.bottom - bounds.bottom
      return
    }
  }
}

// 显式选择优先，直到教师自己滚动右栏。长距离平滑滚动及隐藏后重显都可能跨越多次观察回调。
let trackStream = false
function resumeStreamTracking(): void {
  trackStream = true
}

function scrollCardIntoView(questionId: string, smooth = true): void {
  trackStream = false
  const stream = streamRef.value
  if (!stream) return
  const cards = stream.querySelectorAll<HTMLElement>('[data-question-card]')
  for (const card of cards) {
    if (card.getAttribute('data-question-card') === questionId) {
      const top = stream.scrollTop + card.getBoundingClientRect().top - stream.getBoundingClientRect().top
      stream.scrollTo({ top: top - parseFloat(getComputedStyle(stream).paddingTop), behavior: smooth ? preferredScrollBehavior() : 'instant' })
      return
    }
  }
}

watch(activeFilter, async () => {
  await nextTick()
  scrollRowIntoView(selectedQuestionId.value)
  scrollCardIntoView(selectedQuestionId.value, false)
})

function selectQuestion(questionId: string, { scroll = true } = {}): void {
  selectedQuestionId.value = questionId
  trackStream = false
  scrollRowIntoView(questionId)
  if (scroll) scrollCardIntoView(questionId)
}

watch([focusRequestToken], async () => {
  const target = focusedQuestionId.value
  if (!target) return
  if (!props.source.questions.some((question) => question.question_id === target)) return
  activeFilter.value = 'all'
  selectedQuestionId.value = target
  await nextTick()
  streamRef.value?.closest('.question-review')?.scrollIntoView({ block: 'start' })
  focusRow(target)
  scrollRowIntoView(target)
  scrollCardIntoView(target)
})

function onListKeydown(event: KeyboardEvent): void {
  if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing
    || !(event.target instanceof HTMLElement) || !event.target.closest('[role="option"]')) return
  const key = event.key
  const forward = key === 'ArrowDown' || key === 'j' || key === 'J'
  const backward = key === 'ArrowUp' || key === 'k' || key === 'K'
  if (!forward && !backward && key !== 'Home' && key !== 'End') return
  const list = visibleQuestions.value
  if (list.length === 0) return
  event.preventDefault()
  event.stopPropagation()
  const index = list.findIndex(
    (question) => question.question_id === selectedQuestionId.value,
  )
  const nextIndex = key === 'Home' ? 0 : key === 'End' ? list.length - 1 : index < 0 ? 0
    : Math.min(list.length - 1, Math.max(0, index + (forward ? 1 : -1)))
  const next = list[nextIndex]
  if (!next) return
  selectedQuestionId.value = next.question_id
  void nextTick(() => {
    focusRow(next.question_id)
    scrollRowIntoView(next.question_id)
    scrollCardIntoView(next.question_id, false)
  })
}

// —— 右侧连续预览的滚动联动 ——
let scrollspy: IntersectionObserver | null = null
const streamVisibleIds = new Set<string>()

function syncSelectionFromStream(): void {
  if (!trackStream) return
  const topmost = visibleQuestions.value.find(
    (question) => streamVisibleIds.has(question.question_id),
  )
  if (topmost && topmost.question_id !== selectedQuestionId.value) {
    selectedQuestionId.value = topmost.question_id
    scrollRowIntoView(topmost.question_id)
  }
}

function observeStreamCards(): void {
  scrollspy?.disconnect()
  streamVisibleIds.clear()
  const stream = streamRef.value
  if (!stream || typeof IntersectionObserver !== 'function') return
  scrollspy = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      const id = (entry.target as HTMLElement).getAttribute('data-question-card') ?? ''
      if (entry.isIntersecting) streamVisibleIds.add(id)
      else streamVisibleIds.delete(id)
    }
    syncSelectionFromStream()
  }, { root: stream, rootMargin: '-8% 0px -55% 0px' })
  stream.querySelectorAll('[data-question-card]').forEach((card) => {
    scrollspy?.observe(card)
  })
}

onMounted(() => { void nextTick(observeStreamCards) })
onBeforeUnmount(() => scrollspy?.disconnect())
watch(visibleQuestions, () => { void nextTick(observeStreamCards) })

function stemLine(question: ConfigQuestionPreview): string {
  return question.question_preview.replace(/\s+/g, ' ').trim()
}

const stemHtmlById = computed(() => new Map(props.source.questions.map(question => [
  question.question_id,
  question.rich_content?.question_blocks.find(block => block.kind !== 'table' && block.text.trim() && block.html)?.html ?? '',
])))

const countsByQuestion = computed(() => {
  const counts = new Map<string, { question: number; answer: number }>()
  for (const asset of sourceAssets.value) {
    const decision = assetDecision(asset.asset_id)
    if (decision?.action === 'ignore') continue
    const { questionId, assetKind } = configAssetPlacement(asset, decision)
    if (!questionId || !assetKind) continue
    const count = counts.get(questionId) ?? { question: 0, answer: 0 }
    count[assetKind]++
    counts.set(questionId, count)
  }
  return counts
})

const comparison = ref<Awaited<ReturnType<typeof compareWordMaterial>> | null>(null)
const comparisonOpen = ref(false)
const comparing = ref(false)
const comparisonError = ref('')
let comparisonRequest: AbortController | undefined
function resetComparison() {
  comparisonRequest?.abort()
  comparisonOpen.value = false
  comparing.value = false
  comparisonError.value = ''
  comparison.value = null
}
watch(() => props.source.source_revision, resetComparison)
onBeforeUnmount(resetComparison)

async function toggleComparison() {
  closeMoreActions(true)
  comparisonOpen.value = !comparisonOpen.value
  if (!comparisonOpen.value || comparison.value) return
  comparisonRequest = new AbortController()
  const { signal } = comparisonRequest
  comparing.value = true
  comparisonError.value = ''
  try {
    const result = await compareWordMaterial(props.source.session_id, props.source.source_id, signal)
    if (!signal.aborted) comparison.value = result
  } catch (error) {
    if (!signal.aborted) comparisonError.value = error instanceof Error ? error.message : '原卷对照未完成'
  } finally {
    if (!signal.aborted) comparing.value = false
  }
}

function retryComparison(): void {
  comparisonOpen.value = false
  void toggleComparison()
}

function moveLabel(move: WordMaterialMove) {
  return `${move.kind === 'figure' ? '配图' : '表格'}：第 ${move.from_question_id.slice(1)} 题 → 第 ${move.to_question_id.slice(1)} 题`
}

function hasUnresolvedPicture(qid: string) {
  return uncertainAssets.value.some(asset => asset.candidate_question_ids.includes(qid) && !assetDecision(asset.asset_id))
}

function placementFlags(question: ConfigQuestionPreview): ConfigQuestionFlag[] {
  const flags: ConfigQuestionFlag[] = []
  if (!countsByQuestion.value.get(question.question_id)?.question) {
    for (const kind of question.word_material_refs ?? []) {
      const label = kind === 'figure' ? '题面缺图' : '题面缺表'
      flags.push({ label, title: kind === 'figure' ? '题面引用了配图，当前题面没有配图。' : '题面引用了表格，当前题面没有表格或表格图片。' })
    }
  }
  for (const move of comparison.value?.moves ?? []) {
    if (move.from_question_id === question.question_id || move.to_question_id === question.question_id) {
      flags.push({ label: '原卷归属差异', title: moveLabel(move) })
    }
  }
  return flags
}

async function showComparedQuestion(qid: string) {
  activeFilter.value = 'all'
  await nextTick()
  selectQuestion(qid)
}

const materialRoles = ['question', 'answer'] as const
const materials = ref<Record<string, ConfigMaterialPreview> | null>(null)
const materialError = ref('')
const materialBusy = ref(false)
const moreActions = ref<HTMLDetailsElement | null>(null)

function closeMoreActions(restoreFocus = false): void {
  const menu = moreActions.value
  if (!menu?.open) return
  menu.open = false
  if (restoreFocus) menu.querySelector('summary')?.focus()
}

onClickOutside(moreActions, () => closeMoreActions())

let materialRevision = 0
watch(() => [props.source.source_revision, props.expectedQuestionCount, props.decisions, props.assetDecisions], () => {
  materialRevision += 1
  materials.value = null
  materialError.value = ''
  materialBusy.value = false
}, { deep: true })
async function toggleMaterialPreview(): Promise<void> {
  closeMoreActions(true)
  if (materials.value) {
    materials.value = null
    return
  }
  const revision = ++materialRevision
  materialBusy.value = true
  materialError.value = ''
  try {
    const result = await previewConfigMaterials(props.source.session_id, {
      source_id: props.source.source_id, source_revision: props.source.source_revision,
      decisions: [...props.decisions],
      asset_decisions: [...props.assetDecisions], expected_question_count: props.expectedQuestionCount,
    })
    if (revision === materialRevision) materials.value = result
  } catch (error) {
    if (revision === materialRevision) materialError.value = error instanceof Error ? error.message : '无法读取待发材料'
  } finally {
    if (revision === materialRevision) materialBusy.value = false
  }
}
function originalPdf(question: ConfigQuestionPreview, role: 'question' | 'answer'): boolean {
  return role === 'question' ? props.source.suffix === '.pdf' && question.has_question_asset
    : (props.source.answer_filename ?? props.source.safe_filename).toLowerCase().endsWith('.pdf') && question.has_answer_asset
}
const originalAssets = computed(() => new Map(sourceAssets.value.map(asset => [asset.asset_id, asset.asset_url])))
function sentMaterialProps(questionId: string, kind: 'question' | 'answer') {
  const sent = materials.value?.[questionId]
  const assetIds = kind === 'question' ? sent?.question_assets : sent?.answer_assets
  return {
    fallback: kind === 'question' ? sent?.question_text : sent?.answer_text,
    imageAlt: kind === 'question' ? '题图' : '答案图',
    supplementalImageUrls: (assetIds ?? []).map((id) => originalAssets.value.get(id))
      .filter((url): url is string => url !== undefined),
  }
}
</script>

<template>
  <section class="question-review" aria-labelledby="question-review-title">
    <header class="question-review__bar">
      <h2 id="question-review-title" tabindex="-1">拆题结果</h2>
      <span v-if="source.questions.length" class="question-review__count">
        {{ source.questions.length }} 题
      </span>

      <AppButton v-if="source.questions.length && source.suffix === '.docx' && source.read_method !== 'whole_paper'"
        variant="disclosure" size="small" :loading="comparing" loading-label="正在对照原卷"
        :aria-expanded="comparisonOpen" @click="toggleComparison">
        {{ comparisonOpen && !comparing ? '收起归属对照' : '用原卷核对图表归属' }}
      </AppButton>
      <details v-if="source.questions.length" ref="moreActions" class="question-review__more fx-disclosure-popover"
        @keydown.esc="closeMoreActions(true)">
        <summary>
          {{ materialBusy ? '正在读取材料…' : '更多操作' }}
          <ChevronDown :size="14" aria-hidden="true" />
        </summary>
        <div class="question-review__more-options">
          <AppButton variant="ghost" :disabled="materialBusy" :aria-expanded="!!materials" @click="toggleMaterialPreview">
            {{ materials ? '收起待发材料' : '查看待发材料' }}
          </AppButton>
        </div>
      </details>
      <div v-if="attentionCount || failedCount || bankCount || activeFilter !== 'all'"
        class="question-review__filters" role="group" aria-label="按问题筛选">
        <button
          type="button"
          :class="{ 'is-active': activeFilter === 'all' }"
          :aria-pressed="activeFilter === 'all'"
          @click="activeFilter = 'all'"
        >全部</button>
        <button
          v-if="attentionCount || activeFilter === 'attention'"
          type="button"
          :class="{ 'is-active': activeFilter === 'attention' }"
          :aria-pressed="activeFilter === 'attention'"
          @click="activeFilter = 'attention'"
        >需核对 {{ attentionCount }}</button>
        <button
          v-if="failedCount || activeFilter === 'failed'"
          type="button"
          :class="{ 'is-active': activeFilter === 'failed' }"
          :aria-pressed="activeFilter === 'failed'"
          @click="activeFilter = 'failed'"
        >入库异常 {{ failedCount }}</button>
        <button
          v-if="bankCount || activeFilter === 'bank'"
          type="button"
          :class="{ 'is-active': activeFilter === 'bank' }"
          :aria-pressed="activeFilter === 'bank'"
          @click="activeFilter = 'bank'"
        >题库已有 {{ bankCount }}</button>
      </div>
      <span v-if="visibleQuestions.length > 1" class="question-review__key-hint">题目列表可用 ↑ ↓ 切换</span>
      <span
        v-if="duplicatesUnavailable"
        class="question-review__dup-offline"
      >查重暂不可用</span>
      <div v-if="ignoredAssets.length" class="question-review__ignored-tray">
        <button
          type="button"
          class="question-review__ignored-toggle app-disclosure app-disclosure--caret"
          :aria-expanded="ignoredExpanded"
          @click="ignoredExpanded = !ignoredExpanded"
        >已忽略 {{ ignoredAssets.length }} 张</button>
      </div>
    </header>
    <Transition name="fx-disclosure">
      <ul
        v-if="ignoredAssets.length && ignoredExpanded"
        class="question-review__ignored-list"
      >
        <li
          v-for="asset in ignoredAssets"
          :key="asset.asset_id"
          class="question-review__ignored-item"
        >
          <img :src="asset.asset_url" :alt="`${asset.asset_id} 已忽略图片`">
          <div><strong>疑难图片 · {{ asset.candidate_question_ids.join(' / ') }}</strong><small>已忽略，不会发送给AI</small></div>
          <AppButton
            variant="secondary"
            class="question-review__restore-button"
            :aria-label="`恢复疑难图片 ${asset.candidate_question_ids.join(' / ')} 到待归属提醒区`"
            @click="restoreAsset(asset.asset_id)"
          >恢复</AppButton>
        </li>
      </ul>
    </Transition>

    <div class="question-review__notices config-notice-row">
      <FeedbackBanner v-if="lastAssetEdit" tone="info" :description="lastAssetEdit.label" action-label="撤销"
        dismissible @action="undoAssetEdit" @dismiss="lastAssetEdit = null" />
      <Transition name="fx-disclosure">
        <section
          v-if="comparisonOpen"
          class="question-review__comparison app-notice"
          :class="{ 'question-review__comparison--details': comparison && (comparison.moves.length > 0 || comparison.warnings.length > 0) }"
          aria-label="原卷归属对照"
          aria-live="polite"
        >
          <StatePanel v-if="comparisonError" kind="error" compact :title="comparisonError"
            retry-label="重新对照" @retry="retryComparison" />
          <template v-if="comparison">
            <strong>{{ comparison.moves.length ? `题面图表有 ${comparison.moves.length} 处归属差异` : comparison.warnings.length ? '部分材料需要核对' : '已定位的题面图表未发现归属差异' }}</strong>
            <span>只读对照，原考试数据未修改。</span>
            <ul v-if="comparison.moves.length">
              <li v-for="(move, index) in comparison.moves" :key="index">
                <img v-if="move.kind === 'figure'" :src="assetUrl(move.from_question_id, 'question') + '/' + move.asset_index" alt="原题配图">
                <strong>{{ moveLabel(move) }}</strong>
                <AppButton size="small" variant="secondary" @click="showComparedQuestion(move.from_question_id)">看原位置</AppButton>
                <AppButton size="small" variant="secondary" @click="showComparedQuestion(move.to_question_id)">看对应题</AppButton>
              </li>
            </ul>
            <p v-for="warning in comparison.warnings" :key="warning">{{ warning }}</p>
          </template>
          <span v-if="comparing" role="status">正在本机重新拆题并比较归属…</span>
        </section>
      </Transition>
      <StatePanel v-if="materialError" compact kind="error" :title="materialError" retry-label="重新读取待发材料" @retry="toggleMaterialPreview" />
      <AppButton v-if="materials" variant="disclosure" size="small" :aria-expanded="true" @click="toggleMaterialPreview">收起待发材料</AppButton>
    </div>
    <StatePanel v-if="!source.questions.length" compact kind="empty" title="没有识别到题目"
      description="当前文件已接收。请核对试卷和答案后，点击「更换文件」重新拆题。" />
    <StatePanel v-else-if="!visibleQuestions.length" compact kind="empty" title="当前筛选下没有题目">
      <template #actions><AppButton size="small" @click="showAllQuestions">查看全部题目</AppButton></template>
    </StatePanel>
    <div v-else class="question-review__split">
      <ol
        ref="listRef"
        class="question-review__list"
        role="listbox"
        aria-label="拆题结果列表"
        @keydown="onListKeydown"
      >
        <template v-for="question in visibleQuestions" :key="question.question_id">
          <li
            v-for="candidate in candidatesBefore(question.question_id)"
            :key="candidate.asset_id"
            class="question-review__asset-between"
          >
            <img :src="candidate.asset_url" :alt="`${candidate.asset_id} 待归属图片`" draggable="true" @dragstart="startAssetDrag(candidate.asset_id, $event)">
            <div><strong>待归属图片</strong><small>原卷 {{ candidate.candidate_question_ids.join(' 与 ') }} 之间</small></div>
            <AppIconButton
              type="button"
              class="question-review__ignore-button"
              label="忽略这张图片，不发送给AI"
              :aria-pressed="false"
              @click="ignoreAsset(candidate.asset_id)"
             variant="secondary" size="small" icon="close" />
          </li>
          <li
            class="question-review__row"
            :class="{
              'is-exception': isFailedState(question),
              'is-selected': question.question_id === selectedQuestionId,
            }"
            :data-question-row="question.question_id"
            @dragover.prevent
            @drop.prevent="dropCandidate(question.question_id, 'question', $event)"
          >
            <button
              type="button"
              class="question-review__row-button"
              role="option"
              :tabindex="question.question_id === selectedQuestionId ? 0 : -1"
              :aria-selected="question.question_id === selectedQuestionId"
              @click="selectQuestion(question.question_id)"
            >
              <span class="question-review__dot" :class="placementFlags(question).length || hasUnresolvedPicture(question.question_id)
                ? 'is-review' : `is-${stateOf(question.question_id) || 'idle'}`" aria-hidden="true">●</span>
              <strong class="question-review__id">{{ question.question_id }}</strong>
              <span class="question-review__type-chip">{{ questionTypeLabel(question) }}</span>
              <QuestionHtmlBlock class="question-review__stem" :title="stemLine(question)"
                :html="stemHtmlById.get(question.question_id)" :text="stemLine(question)" inline typeset-text />
              <QuestionHtmlBlock class="question-review__answer-mini" :title="question.answer_preview"
                :text="question.answer_preview" inline />
              <span
                v-for="flag in questionTags(question).slice(0, 1)"
                :key="flag.label"
                class="question-review__flag"
                :class="flag.tone ? `question-review__flag--${flag.tone}` : ''"
                :title="flag.title"
              >{{ flag.label }}</span>
              <span
                v-if="questionTags(question).length > 1"
                class="question-review__flag-more"
                :title="questionTags(question).slice(1).map((flag) => `${flag.label}：${flag.title}`).join('\n')"
              >+{{ questionTags(question).length - 1 }}</span>
              <span
                v-if="countsByQuestion.has(question.question_id)"
                class="question-review__asset-count"
              >题面 {{ countsByQuestion.get(question.question_id)?.question }} 图 · 答案 {{ countsByQuestion.get(question.question_id)?.answer }} 图</span>
            </button>
          </li>
        </template>
      </ol>

      <div ref="streamRef" class="question-review__stream" aria-label="整卷预览"
        @wheel.passive="resumeStreamTracking" @touchmove.passive="resumeStreamTracking"
        @pointerdown.self="resumeStreamTracking" @keydown.self="resumeStreamTracking">
        <template v-for="question in visibleQuestions" :key="question.question_id">
          <div
            v-for="candidate in candidatesBefore(question.question_id)"
            :key="candidate.asset_id"
            class="question-review__asset-between question-review__asset-between--stream"
          >
            <img :src="candidate.asset_url" :alt="`${candidate.asset_id} 待归属图片`" draggable="true" @dragstart="startAssetDrag(candidate.asset_id, $event)">
            <div><strong>这张{{ candidate.asset_kind === 'answer' ? '答案图' : '题图' }}属于哪道题？</strong>
              <span>
                <AppButton v-for="qid in candidate.candidate_question_ids" :key="qid" variant="secondary" size="small"
                  @click="bindAsset(candidate.asset_id, qid, candidate.asset_kind)">归到 {{ qid }}</AppButton>
              </span>
            </div>
            <AppIconButton
              type="button"
              class="question-review__ignore-button"
              label="忽略这张图片，不发送给AI"
              :aria-pressed="false"
              @click="ignoreAsset(candidate.asset_id)"
             variant="secondary" size="small" icon="close" />
          </div>
          <article
            class="question-review__card"
            :class="{ 'is-focused': question.question_id === selectedQuestionId }"
            :data-question-card="question.question_id"
            @focusin="selectQuestion(question.question_id, { scroll: false })"
          >
            <header class="question-review__detail-head">
              <strong class="question-review__id">{{ question.question_id }}</strong>
              <TSelect
                v-if="question.question_id === selectedQuestionId"
                v-select-input
                class="question-review__type-select"
                size="small"
                aria-label="指定题型"
                :value="decisionFor(question.question_id)?.question_type"
                :placeholder="questionTypeLabel(question)"
                @change="confirmQuestionType(question.question_id, $event)"
              >
                <TOption value="" label="随逐题分析识别" />
                <TOption v-for="type in QUESTION_TYPES" :key="type" :value="type" :label="questionTypeLabels[type]" />
              </TSelect>
              <span v-else class="question-review__type-chip">{{ questionTypeLabel(question) }}</span>
              <span
                v-for="flag in cardFlags(question).slice(0, 1)"
                :key="flag.label"
                class="question-review__flag"
                :class="flag.tone ? `question-review__flag--${flag.tone}` : ''"
                :title="flag.title"
              >{{ flag.label }}</span>
              <span
                v-if="cardFlags(question).length > 1"
                class="question-review__flag-more"
                :title="cardFlags(question).slice(1).map((flag) => `${flag.label}：${flag.title}`).join('\n')"
              >+{{ cardFlags(question).length - 1 }}</span>
              <p v-if="generationStateOf(question.question_id)?.reason === 'classification_pending'" class="app-notice" role="status">
                本题评分步骤已就绪，知识点或关键步骤关联待补。
              </p>
              <p v-else-if="generationStateOf(question.question_id)?.reason === 'question_bank_intake'" class="question-review__type-check app-notice" role="alert">
                <strong>本题入库未完成。</strong>分析结果已保留，具体原因见「分析结果」。
              </p>
              <p v-for="flag in placementFlags(question)" :key="flag.title" class="question-review__type-check app-notice" role="status">{{ flag.title }}</p>
              <p v-for="note in question.placement_notes" :key="note" class="question-review__placement-note app-notice" title="自动拆题时的图表归属">{{ note }}</p>
              <p
                v-for="warning in (question.parse_warnings ?? []).filter(w => !w.startsWith('浮动配图归属待核对：') || hasUnresolvedPicture(question.question_id))"
                :key="warning"
                class="question-review__type-check app-notice"
                role="status"
              >
                <strong>来源需核对：</strong>{{ warning }}
              </p>
            </header>
            <div
              v-if="duplicateFor(question.question_id)"
              class="question-review__dup-line"
            >
              <span
                class="question-review__flag"
                :class="`question-review__flag--${configSourceDuplicateTag(duplicateFor(question.question_id)!, decisionFor(question.question_id))?.tone ?? 'warning'}`"
                :title="configSourceDuplicateTag(duplicateFor(question.question_id)!, decisionFor(question.question_id))?.title"
              >{{ configSourceDuplicateTag(duplicateFor(question.question_id)!, decisionFor(question.question_id))?.label }}</span>
              <span
                class="question-review__dup-meta"
                :title="`《${duplicateFor(question.question_id)!.matched_paper_title}》${duplicateFor(question.question_id)!.matched_question_number ? `第${duplicateFor(question.question_id)!.matched_question_number}题` : ''}`"
              >《{{ duplicateFor(question.question_id)!.matched_paper_title }}》<template v-if="duplicateFor(question.question_id)!.matched_question_number">第{{ duplicateFor(question.question_id)!.matched_question_number }}题</template></span>
              <AppButton
                variant="secondary"
                size="small"
                @click="openDuplicateCompare(question.question_id)"
              >对照</AppButton>
            </div>
            <AppButton v-if="generationStateOf(question.question_id)?.category === 'duplicate_analysis_missing' && !duplicateDecisionRecorded(decisionFor(question.question_id))"
              variant="secondary" size="small"
              @click="applyDuplicateDecision({ question_id: question.question_id, excluded: decisionFor(question.question_id)?.excluded ?? false, bank_match: 'reanalyze' })"
            >按本卷材料重新分析这道题</AppButton>

            <template v-if="materials?.[question.question_id] && question.question_id === selectedQuestionId">
              <div v-for="role in materialRoles" :key="role" class="question-review__pair question-review__material">
                <section class="question-review__paper-panel">
                  <header><strong>{{ source.read_method === 'whole_paper'
                    ? (originalPdf(question, role) ? (role === 'question' ? '原卷页' : '原参考答案页') : '整卷识读稿')
                    : (role === 'question' ? '原题面' : '原参考答案') }}</strong></header>
                  <img v-if="originalPdf(question, role)" :src="assetUrl(question.question_id, role)" :alt="role === 'question' ? '原卷题区' : '原答案题区'">
                  <QuestionContentRenderer v-else :blocks="sourceQuestionBlocks(question, role)"
                    :fallback="role === 'question' ? question.question_preview : question.answer_preview" />
                </section>
                <section class="question-review__paper-panel">
                  <header><strong>{{ role === 'question' ? '待发题面' : '待发参考答案' }}</strong></header>
                  <QuestionContentRenderer v-bind="sentMaterialProps(question.question_id, role)" />
                </section>
              </div>
            </template>
            <div v-else class="question-review__pair">
              <section
                class="question-review__paper-panel"
                :data-question-panel="question.question_id"
                @dragover.prevent
                @drop.prevent="dropCandidate(question.question_id, 'question', $event)"
              >
                <header>
                  <strong>题目</strong>
                  <AppButton
                    v-if="question.scan_review"
                    variant="secondary"
                    size="small"
                    @click="scanQuestion = question"
                  >{{ question.scan_review.issues.length ? '核对并修改题面' : '对照原图并编辑' }}</AppButton>
                  <span v-if="question.question_id === selectedQuestionId && source.suffix === '.docx' && placedAssets(question.question_id, 'question').length">
                    拖到对应题目可改配图归属
                  </span>
                </header>
                <div :data-question-content="question.question_id">
                  <QuestionContentRenderer
                    :blocks="textBlocks(question, 'question')"
                    :fallback="question.question_preview"
                    empty-label="题目文字未提供预览。"
                  />
                </div>
                <div v-if="placedAssets(question.question_id, 'question').length" class="question-review__image-well" :data-image-count="placedAssets(question.question_id, 'question').length" :aria-label="`${question.question_id} 题目图片放置区`">
                  <div
                    v-for="(asset, index) in placedAssets(question.question_id, 'question')"
                    :key="asset.asset_id"
                    class="question-review__placed-asset"
                    :class="{ 'is-ignored': isIgnored(asset.asset_id) }"
                  >
                    <img
                      :src="asset.asset_url"
                      :alt="`${question.question_id} 题目图 ${index + 1}`"
                      draggable="true"
                      :data-asset-id="asset.asset_id"
                      @dragstart="startAssetDrag(asset.asset_id, $event)"
                    >
                    <small v-if="asset.candidate_question_ids.length" class="question-review__asset-location">
                      原卷 {{ asset.candidate_question_ids.join(' 与 ') }} 之间 · 当前归 {{ question.question_id }}
                    </small>
                    <small v-else-if="asset.question_id && asset.question_id !== question.question_id" class="question-review__asset-location">
                      拆题时归 {{ asset.question_id }} · 当前归 {{ question.question_id }}
                    </small>
                    <AppIconButton
                      type="button"
                      class="question-review__ignore-button"
                      :label="isIgnored(asset.asset_id) ? '撤销忽略这张图片' : '忽略这张图片，不发送给AI'"
                      :aria-pressed="isIgnored(asset.asset_id)"
                      @click="ignoreAsset(asset.asset_id)"
                     variant="secondary" size="small" icon="close" />
                  </div>
                </div>
              </section>

              <section
                class="question-review__paper-panel question-review__paper-panel--answer"
                :data-answer-panel="question.question_id"
                @dragover.prevent
                @drop.prevent="dropCandidate(question.question_id, 'answer', $event)"
              >
                <header><strong>答案</strong><span class="question-review__answer-status">{{ answerStatus(question) }}</span></header>
                <div
                  class="question-review__answer-flow is-clamped"
                  :data-answer-content="question.question_id"
                >
                  <QuestionContentRenderer
                    :blocks="textBlocks(question, 'answer')"
                    :fallback="question.answer_preview"
                    :empty-label="question.answer_present ? '请查看原答案图。' : '生成的参考答案可在评分标准编辑中查看。'"
                    typeset-text
                  />
                </div>
                <div class="question-review__answer-actions">
                  <QuestionAnswerPreview :title="`本卷 · ${question.question_id}`">
                    <QuestionContentRenderer v-bind="previewProps(question, 'answer')" empty-label="答案内容暂未识别。" />
                    <template #stem>
                      <QuestionContentRenderer v-bind="previewProps(question, 'question')" />
                    </template>
                  </QuestionAnswerPreview>
                </div>
                <div v-if="placedAssets(question.question_id, 'answer').length" class="question-review__image-well" :data-image-count="placedAssets(question.question_id, 'answer').length" :aria-label="`${question.question_id} 答案图片放置区`">
                  <div
                    v-for="(asset, index) in placedAssets(question.question_id, 'answer')"
                    :key="asset.asset_id"
                    class="question-review__placed-asset"
                    :class="{ 'is-ignored': isIgnored(asset.asset_id) }"
                  >
                    <img
                      :src="asset.asset_url"
                      :alt="`${question.question_id} 答案图 ${index + 1}`"
                      draggable="true"
                      :data-asset-id="asset.asset_id"
                      @dragstart="startAssetDrag(asset.asset_id, $event)"
                    >
                    <AppIconButton
                      type="button"
                      class="question-review__ignore-button"
                      :label="isIgnored(asset.asset_id) ? '撤销忽略这张图片' : '忽略这张图片，不发送给AI'"
                      :aria-pressed="isIgnored(asset.asset_id)"
                      @click="ignoreAsset(asset.asset_id)"
                     variant="secondary" size="small" icon="close" />
                  </div>
                </div>
              </section>
            </div>
          </article>
        </template>
      </div>
    </div>


    <ScanQuestionReviewDialog
      v-if="scanQuestion"
      :source="source"
      :question="scanQuestion"
      @close="scanQuestion = null"
      @saved="(updated, id) => { scanQuestion = null; emit('scan-saved', updated, id) }"
    />
    <DuplicateCompareDialog
      :item="compareItem"
      :question="compareQuestion"
      :question-assets="compareQuestion ? placedAssets(compareQuestion.question_id, 'question') : []"
      :answer-assets="compareQuestion ? placedAssets(compareQuestion.question_id, 'answer') : []"
      :decision="compareQuestion ? decisionFor(compareQuestion.question_id) : undefined"
      :index="Math.max(compareIndex, 0)"
      :total="compareItems.length"
      @close="closeDuplicateCompare"
      @prev="stepDuplicateCompare(-1)"
      @next="stepDuplicateCompare(1)"
      @decide="applyDuplicateDecision"
      @reset="compareQuestion && resetDuplicateDecision(compareQuestion.question_id)"
    />
  </section>
</template>

<style scoped>
.question-review { scroll-margin-top: var(--config-page-header-height); }
.question-review__key-hint { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.question-review__row-button:focus-visible { outline: 2px solid var(--color-accent); outline-offset: -2px; }
.question-review__material img { max-width: 100%; height: auto; }
.question-review__bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-4);
  border-block-end: var(--border-width) solid var(--color-border-default);
}

.question-review__bar h2 {
  margin: 0;
  font-size: var(--font-size-h3);
  line-height: var(--line-height-tight);
}

.question-review__more { position: relative; }
.question-review__more > summary {
  display: flex;
  align-items: center;
  gap: var(--space-1);
  min-height: var(--control-height-default);
  padding-inline: var(--space-2);
  border-radius: var(--radius-control);
  color: var(--color-text-secondary);
  list-style: none;
}
.question-review__more > summary::-webkit-details-marker { display: none; }
.question-review__more > summary:hover,
.question-review__more[open] > summary { background: var(--color-bg-subtle); }
.question-review__more-options {
  position: absolute;
  z-index: 8;
  inset-block-start: calc(100% + var(--space-1));
  inset-inline-start: 0;
  inline-size: max-content;
  padding: var(--space-1);
  border: var(--border-width) solid var(--color-border-default);
  border-radius: var(--radius-panel);
  background: var(--color-bg-surface);
  box-shadow: var(--shadow-overlay);
}

.question-review__filters {
  display: inline-flex;
  gap: var(--space-1);
  padding: 2px;
  border: var(--border-width) solid var(--color-border-default);
  border-radius: var(--radius-control);
  background: var(--color-bg-subtle);
}

.question-review__filters button {
  min-height: var(--control-height-small);
  padding: 0 var(--space-2);
  border: 0;
  border-radius: var(--radius-tag);
  background: transparent;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  cursor: pointer;
}

.question-review__filters button.is-active {
  background: var(--color-bg-surface);
  color: var(--color-text-primary);
  font-weight: var(--font-weight-medium);
  box-shadow: var(--shadow-raised);
}

.question-review__ignored-tray {
  margin-inline-start: auto;
}
.question-review__ignored-toggle {
  display: flex;
  align-items: baseline;
  justify-self: start;
  gap: var(--space-2);
  border: 0;
  background: transparent;
  color: var(--color-text-primary);
  font-size: var(--font-size-caption);
  cursor: pointer;
}
.question-review__ignored-toggle small { color: var(--color-text-secondary); }
.question-review__ignored-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: var(--space-2);
  margin: 0;
  padding: 0;
  list-style: none;
}
.question-review__ignored-item {
  display: grid;
  grid-template-columns: 64px minmax(0, 1fr) auto;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-2);
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-sm);
  background: var(--card);
}
.question-review__ignored-item img { width: 64px; height: 64px; object-fit: contain; filter: grayscale(1); opacity: .55; }
.question-review__ignored-item small { display: block; color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.question-review__restore-button {
  min-height: var(--control-height-default);
  padding-inline: var(--space-3);
  border: 1px solid var(--color-border-strong);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-accent);
  font-size: var(--font-size-caption);
  cursor: pointer;
}
.question-review__restore-button:hover,
.question-review__restore-button:focus-visible { border-color: var(--color-accent); background: color-mix(in srgb, var(--color-accent) 8%, transparent); }
.question-review__split {
  display: grid;
  grid-template-columns: minmax(320px, 400px) minmax(0, 1fr);
  align-items: start;
  min-height: 0;
}

.question-review__list {
  position: sticky;
  top: 0;
  display: grid;
  align-content: start;
  gap: 0;
  max-height: max(300px, calc(100dvh - var(--config-page-header-height) - 185px));
  margin: 0;
  padding: 0;
  overflow: auto;
  border: 0;
  border-inline-end: var(--border-width) solid var(--color-border-default);
  list-style: none;
}

.question-review__row {
  position: relative;
  min-width: 0;
  border-block-end: var(--border-width) solid var(--color-border-subtle);
}

.question-review__notices {
  padding: var(--space-2) var(--space-4);
  border-block-end: var(--border-width) solid var(--color-border-default);
}
.question-review__comparison > p[role="alert"] { margin: 0; }
.question-review__comparison--details { flex-basis: 100%; }
.question-review__comparison > span { margin-inline-start: var(--space-2); }
.question-review__placement-note { margin: 0; }
.question-review__comparison > span,
.question-review__placement-note,
.question-review__asset-location {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}
.question-review__asset-location { overflow-wrap: anywhere; }
.question-review__comparison ul { margin: 6px 0; padding: 0; max-height: 200px; overflow: auto; }
.question-review__comparison li { display: flex; align-items: center; gap: 10px; padding-block: 4px; }
.question-review__comparison img { width: 52px; height: 42px; object-fit: contain; }

.question-review__row-button {
  display: grid;
  width: 100%;
  min-height: 40px;
  align-items: center;
  grid-template-columns: auto auto auto minmax(0, 1fr) auto auto;
  gap: var(--space-2);
  padding: 0 var(--space-3) 0 var(--space-2);
  border: 0;
  border-inline-start: 3px solid transparent;
  background: transparent;
  color: var(--color-text-primary);
  font-size: var(--font-size-dense);
  text-align: start;
  cursor: pointer;
}

.question-review__row-button:hover { background: var(--color-bg-subtle); }
.question-review__row-button:focus-visible {
  outline: none;
  box-shadow: inset var(--focus-ring);
}

.question-review__row.is-selected .question-review__row-button {
  border-inline-start-color: var(--color-accent);
  background: var(--color-accent-subtle);
}

.question-review__dot { font-size: var(--font-size-caption); }
.question-review__dot.is-review { color: var(--color-warning); }
.question-review__dot.is-passed { color: var(--color-success); }
.question-review__dot.is-blocked,
.question-review__dot.is-failed { color: var(--color-danger); }
.question-review__dot.is-pending,
.question-review__dot.is-running,
.question-review__dot.is-idle { color: var(--color-text-muted); }

.question-review__id { font-size: var(--font-size-dense); }

.question-review__type-chip {
  max-width: 88px;
  padding: 1px var(--space-2);
  overflow: hidden;
  border: var(--border-width) solid var(--color-border-default);
  border-radius: var(--radius-tag);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.question-review__type-select { width: 104px; }

.question-review__stem {
  min-width: 0;
  overflow: hidden;
  color: var(--color-text-secondary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.question-review__answer-mini {
  max-width: 72px;
  overflow: hidden;
  color: var(--color-text-primary);
  font-size: var(--font-size-caption);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.question-review__warn { color: var(--color-warning); font-size: var(--font-size-caption); }
.question-review__asset-count {
  grid-column: 2 / -1;
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
  white-space: nowrap;
}

.question-review__flag {
  flex: 0 0 auto;
  max-width: 96px;
  padding: 1px var(--space-2);
  overflow: hidden;
  border: var(--border-width) solid color-mix(in srgb, var(--color-warning) 55%, transparent);
  border-radius: var(--radius-tag);
  background: var(--color-warning-subtle);
  color: var(--color-warning);
  font-size: var(--font-size-caption);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.question-review__flag-more {
  flex: 0 0 auto;
  color: var(--color-warning);
  font-size: var(--font-size-caption);
}

.question-review__dup-offline {
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
}

.question-review__flag--neutral {
  border-color: var(--color-border-default);
  background: var(--secondary);
  color: var(--color-text-secondary);
}

.question-review__flag--info {
  border-color: color-mix(in srgb, var(--color-accent) 45%, transparent);
  background: var(--color-accent-subtle);
  color: var(--color-accent);
}

.question-review__dup-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
  margin-block-start: var(--space-1);
  font-size: var(--font-size-caption);
}

.question-review__dup-meta {
  overflow: hidden;
  color: var(--color-text-secondary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.question-review__stream {
  position: sticky;
  top: 0;
  min-width: 0;
  max-height: max(300px, calc(100dvh - var(--config-page-header-height) - 185px));
  overflow: auto;
  padding: var(--space-3) var(--space-4);
  scroll-padding-top: var(--space-3);
}

.question-review__card {
  min-width: 0;
  padding: var(--space-3);
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-control);
  background: var(--color-bg-surface);
  transition: border-color 160ms ease, box-shadow 160ms ease;
}
.question-review__card + .question-review__card,
.question-review__card + .question-review__asset-between--stream,
.question-review__asset-between--stream + .question-review__card {
  margin-block-start: var(--space-3);
}
.question-review__card.is-focused {
  border-color: var(--color-accent);
  box-shadow: 0 0 0 1px var(--color-accent);
}

.question-review__detail-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-block-end: var(--space-2);
}

.question-review__detail-head .question-review__id {
  font-size: var(--font-size-h3);
}

.question-review__asset-between { position: relative; display: grid; grid-template-columns: 56px minmax(0, 1fr); align-items: center; gap: var(--space-2); padding: var(--space-2) 44px var(--space-2) var(--space-2); border-block-end: 1px solid var(--color-warning); background: var(--color-warning-subtle); }
.question-review__asset-between--stream {
  border: 1px solid var(--color-warning);
  border-radius: var(--radius-control);
}
.question-review__asset-between img { width: 56px; height: 44px; object-fit: contain; cursor: grab; }
.question-review__asset-between small { display: block; color: var(--color-text-secondary); }

.question-review__ignore-button {
  position: absolute;
  inset-block-start: var(--space-2);
  inset-inline-end: var(--space-2);
}
.question-review__ignore-button[aria-pressed="true"] {
  --color-border-strong: var(--color-danger);
  --color-bg-surface: var(--color-danger);
  --color-text-secondary: var(--destructive-foreground);
  --color-text-primary: var(--destructive-foreground);
  --color-text-muted: var(--color-danger); }

.question-review__row.is-exception .question-review__row-button {
  background: color-mix(in srgb, var(--color-danger-subtle) 45%, var(--color-bg-surface));
}
.question-review__type-check { margin: 0; padding: var(--space-2) var(--space-3); border-inline-start: 3px solid var(--color-warning); background: var(--color-warning-subtle); }
.question-review__type-check strong { color: var(--color-warning); }
.question-review__pair {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  align-items: stretch;
  gap: var(--space-3);
  min-width: 0;
}

.question-review__paper-panel {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr) auto;
  align-content: start;
  gap: var(--space-2);
  min-width: 0;
  overflow: visible;
  padding: var(--space-3);
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-control);
  background: var(--color-bg-surface);
}

.question-review__paper-panel > [data-question-content] {
  min-width: 0;
  max-width: 100%;
}

.question-review__paper-panel--answer { background: var(--secondary); }

.question-review__answer-flow {
  position: relative;
  min-width: 0;
  min-height: 0;
  max-width: 100%;
}

.question-review__answer-flow.is-clamped {
  max-height: 11.2em;
  overflow: hidden;
}

.question-review__answer-flow.is-clamped::after {
  position: absolute;
  inset-inline: 0;
  inset-block-end: 0;
  height: 2.4em;
  background: linear-gradient(to bottom, transparent, var(--secondary));
  content: '';
  pointer-events: none;
}

.question-review__answer-actions {
  display: flex;
  gap: var(--space-2);
}

.question-review__paper-panel > header {
  display: flex;
  justify-content: space-between;
  gap: var(--space-2);
  padding-bottom: var(--space-2);
  border-bottom: 1px solid var(--color-border);
}

.question-review__paper-panel > header span {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}

.question-review__image-well {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  min-height: 54px;
  padding: var(--space-2);
  border: 1px dashed var(--color-border-strong);
  border-radius: var(--radius-sm);
  background: var(--secondary);
}

.question-review__image-well[data-image-count="3"],
.question-review__image-well[data-image-count="4"] {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
}

.question-review__image-well[data-image-count="3"] {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.question-review__placed-asset {
  position: relative;
  display: grid;
  gap: var(--space-1);
  width: min(100%, 240px);
  padding: var(--space-1);
}

.question-review__image-well[data-image-count="3"] .question-review__placed-asset,
.question-review__image-well[data-image-count="4"] .question-review__placed-asset {
  min-width: 0;
  width: auto;
}

.question-review__placed-asset > img {
  max-width: min(100%, 240px);
  max-height: 180px;
  object-fit: contain;
  cursor: grab;
}

.question-review__image-well[data-image-count="3"] .question-review__placed-asset > img,
.question-review__image-well[data-image-count="4"] .question-review__placed-asset > img {
  max-height: 96px;
  max-width: 100%;
  width: 100%;
}

.question-review__placed-asset.is-ignored,
.question-review__asset-between.is-ignored {
  overflow: hidden;
}

.question-review__placed-asset.is-ignored > img,
.question-review__asset-between.is-ignored > img {
  filter: grayscale(1);
  opacity: .28;
}

.question-review__placed-asset.is-ignored::before,
.question-review__placed-asset.is-ignored::after,
.question-review__asset-between.is-ignored::before,
.question-review__asset-between.is-ignored::after {
  position: absolute;
  z-index: 1;
  inset-block-start: 50%;
  inset-inline-start: 50%;
  width: min(74%, 170px);
  height: 4px;
  border-radius: 999px;
  background: var(--color-danger);
  content: '';
  pointer-events: none;
  transform-origin: center;
  animation: question-review-cross-in 180ms ease-out both;
}
.question-review__placed-asset.is-ignored::before,
.question-review__asset-between.is-ignored::before { transform: translate(-50%, -50%) rotate(38deg); }
.question-review__placed-asset.is-ignored::after,
.question-review__asset-between.is-ignored::after { transform: translate(-50%, -50%) rotate(-38deg); }
.question-review__placed-asset.is-ignored .question-review__ignore-button,
.question-review__asset-between.is-ignored .question-review__ignore-button { z-index: 2; }

@keyframes question-review-cross-in {
  from { opacity: 0; scale: .55 1; }
  to { opacity: 1; scale: 1 1; }
}

@media (prefers-reduced-motion: reduce) {
  .question-review__placed-asset.is-ignored::before,
  .question-review__placed-asset.is-ignored::after,
  .question-review__asset-between.is-ignored::before,
  .question-review__asset-between.is-ignored::after { animation: none; }
}

.question-review__placed-asset .app-select {
  width: 100%;
  --app-control-height: var(--control-height-default);
}

.question-review__image-well > span {
  align-self: center;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}

@media (max-width: 900px) {
  .question-review__pair { grid-template-columns: minmax(0, 1fr); }
}

@media (max-width: 1100px) {
  .question-review__split { grid-template-columns: minmax(0, 1fr); }
  .question-review__list {
    position: static;
    max-height: 320px;
    border-inline-end: 0;
    border-block-end: var(--border-width) solid var(--color-border-default);
  }
  .question-review__stream {
    position: static;
    max-height: 60vh;
  }
}

@media (max-width: 520px) {
  .question-review__image-well[data-image-count="4"] {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
