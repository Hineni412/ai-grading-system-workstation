<script setup lang="ts">
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import AppButton from '../design-system/AppButton.vue'
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useEventListener, useResizeObserver } from '@vueuse/core'

import type { ConfigEditorCommand, ConfigEditorEdit, ConfigEditorIssue, ConfigEditorRow } from '../../api/config-workspace'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'

const props = withDefaults(defineProps<{
  rows: ConfigEditorRow[]
  totalScore: number | null
  originalScores?: boolean
  issues?: ConfigEditorIssue[]
  disabled?: boolean
  showRegenerationActions?: boolean
  canRegenerateBatched?: boolean
  regenerationBusy?: boolean
  regenerationMode?: 'batched' | null
  regenerationSubmitting?: boolean
  regenerationQuestionIds?: string[]
  regenerationMessage?: string
  regenerationError?: string
  structureEditable?: boolean
  structureQuestion?: string
  structureCommands?: Extract<ConfigEditorCommand, { kind: 'replace_question_structure' }>[]
  structureBlockedQuestionIds?: string[]
  reviewQuestionIds?: string[]
}>(), {
  issues: () => [],
  originalScores: false,
  disabled: false,
  showRegenerationActions: false,
  canRegenerateBatched: false,
  regenerationBusy: false,
  regenerationMode: null,
  regenerationSubmitting: false,
  regenerationQuestionIds: () => [],
  regenerationMessage: '',
  regenerationError: '',
  structureEditable: false,
  structureQuestion: '',
  structureCommands: () => [],
  structureBlockedQuestionIds: () => [],
  reviewQuestionIds: () => [],
})

const emit = defineEmits<{
  edit: [edit: ConfigEditorEdit]
  validity: [valid: boolean]
  regenerate: []
  'update:structureQuestion': [questionId: string]
  'revert-structure': [questionId: string]
}>()
defineSlots<{
  structure(props: { questionId: string }): unknown
}>()
const root = ref<HTMLElement | null>(null)
const toolbar = ref<HTMLElement | null>(null)
const toolbarHeight = ref(0)
const scrollParent = computed(() => root.value?.closest<HTMLElement>('.main-workspace') ?? null)
const scoreErrors = ref<Record<string, string>>({})
const scoreDrafts = ref<Record<string, string>>({})
const goalDrafts = ref<Record<string, string>>({})
watch(() => props.rows, () => {
  for (const rowId of Object.keys(scoreDrafts.value)) {
    if (!scoreErrors.value[rowId]) delete scoreDrafts.value[rowId]
  }
  for (const rowId of Object.keys(goalDrafts.value)) {
    if (!scoreErrors.value[`${rowId}:goal`]) delete goalDrafts.value[rowId]
  }
}, { deep: true })
const editingRowId = ref<string | null>(null)
const openedEditors = ref(new Set<string>())
const openReferences = ref(new Set<string>())
function toggleReference(key: string, event: Event): void {
  if (event.target !== event.currentTarget || !(event.currentTarget instanceof HTMLDetailsElement)) return
  const next = new Set(openReferences.value)
  if (event.currentTarget.open) next.add(key)
  else next.delete(key)
  openReferences.value = next
}
const choiceScore = ref<number | null>(null)
const fillQuestionScore = ref<number | null>(null)
const blockingIssues = computed(() => props.issues.filter((issue) => issue.severity === 'error'))
const warningIssues = computed(() => [
  ...props.issues.filter((issue) => issue.severity !== 'error' && !issue.code.startsWith('manual_')),
  ...scoreWarnings.value,
])
const totalWarning = computed(() => !props.originalScores && props.totalScore !== null && Math.abs(props.totalScore - 100) > 0.000001)
const scoreWarnings = computed<ConfigEditorIssue[]>(() => {
  if (props.originalScores) return []
  const warnings: ConfigEditorIssue[] = []
  const warn = (code: string, message: string, rowId: string | null = null) => warnings.push({
    code, message: `${message}；可以按当前人工设置保存。`, severity: 'warning', row_id: rowId, field: 'score',
  })
  if (totalWarning.value) warn('manual_total_score', `当前总分为 ${props.totalScore} 分，与自动配分的 100 分不同`)
  const questions = new Map<string, ConfigEditorRow[]>()
  for (const row of props.rows) questions.set(row.question_id, [...(questions.get(row.question_id) ?? []), row])
  const objectiveScores = new Map<string, Set<number>>()
  for (const [id, rows] of questions) {
    const score = rows.reduce((sum, row) => sum + (row.score ?? 0), 0)
    if (score > 18) warn(`manual_question_score:${id}`, `${id} 共 ${score} 分，超过自动配分的单题 18 分上限`, rows[0]!.row_id)
    if (rows.some(row => row.score !== null && (row.score < 0 || !Number.isInteger(row.score)))) {
      warn(`manual_step_score:${id}`, `${id} 含小数或负数分值，超出自动配分的非负整数规则`, rows[0]!.row_id)
    }
    if (objectiveQuestionTypes.has(rows[0]!.question_type)) {
      const type = rows[0]!.question_type
      const scores = objectiveScores.get(type) ?? new Set<number>()
      scores.add(score)
      objectiveScores.set(type, scores)
    }
  }
  if ([...objectiveScores.values()].some(scores => scores.size > 1)) warn('manual_objective_scores', '同类客观题的分值不完全相同')
  return warnings
})
const batchedButtonLabel = computed(() => {
  const ids = props.regenerationQuestionIds.join('、')
  const base = ids ? `重新分析 ${ids}` : '重新分析被拦题目'
  if (props.regenerationMode !== 'batched') return base
  return props.regenerationSubmitting
    ? `正在提交 ${ids || '被拦题目'}…`
    : `正在重新分析 ${ids || '被拦题目'}…`
})
const objectiveQuestionTypes = new Set([
  'choice',
  'fill_blank',
  'judgement',
  'true_false',
  'direct_answer',
])
const choiceQuestionIds = computed(() => [...new Set(
  props.rows.filter((row) => row.question_type === 'choice').map((row) => row.question_id),
)])
const fillQuestionIds = computed(() => [...new Set(
  props.rows.filter((row) => row.question_type === 'fill_blank').map((row) => row.question_id),
)])
const firstRowIds = computed(() => {
  const seen = new Set<string>()
  const first = new Set<string>()
  for (const row of props.rows) {
    const partKey = `${row.question_id}\u0000${row.part_id}`
    if (seen.has(partKey)) continue
    seen.add(partKey)
    first.add(row.row_id)
  }
  return first
})
const scoringGroups = computed(() => {
  const groups = new Map<string, { key: string; title: string; reference: ConfigEditorRow; rows: ConfigEditorRow[]; objective: boolean }>()
  for (const row of props.rows) {
    const objective = isObjective(row)
    const wholeQuestionGroup = objectiveQuestionTypes.has(row.question_type)
    const key = wholeQuestionGroup ? `objective:${row.question_type}` : `${row.question_id}:${row.part_id}`
    let group = groups.get(key)
    if (!group) {
      group = {
        key, objective, reference: row,
        title: wholeQuestionGroup ? (row.question_type === 'choice' ? '选择题' : row.question_type === 'fill_blank' ? '填空题' : '客观题')
          : partTitle(row),
        rows: [],
      }
      groups.set(key, group)
    }
    group.rows.push(row)
  }
  return [...groups.values()]
})

function partTitle(row: ConfigEditorRow): string {
  const label = row.part_label.trim()
  if (label && !/^(?:第\s*[（(]?P?\d+[)）]?\s*问|P\d+|Q\d+(?:\(P?\d+\))?|整题)$/i.test(label)) {
    return `${row.question_id} ${label}`
  }
  if (row.part_id === row.question_id || row.part_id === '整题') return row.question_id
  const number = row.part_id.match(/(?:^P|\(P?)(\d+)\)?$/)?.[1]
  return `${row.question_id} ${number ? `第${number}问` : row.part_label}`
}

function requiresProcess(row: ConfigEditorRow): boolean {
  return !isObjective(row) && !['short_answer_points', 'visual_construction'].includes(row.response_mode ?? '')
}

function identity(row: ConfigEditorRow): string {
  return `${row.question_id} ${row.part_id} ${row.step_id}`
}

function distributedScores(total: number, count: number): number[] {
  if (!Number.isInteger(total)) {
    const unit = total / count
    return Array.from({ length: count }, (_, index) => index === count - 1 ? total - unit * (count - 1) : unit)
  }
  const unit = Math.floor(total / count)
  return Array.from({ length: count }, (_, index) => unit + (index < total - unit * count ? 1 : 0))
}

function applyBulkScore(questionType: 'choice' | 'fill_blank', rawScore: number | null): void {
  const score = Number(rawScore)
  if (rawScore === null || !Number.isFinite(score) || props.disabled) return
  const ids = questionType === 'choice' ? choiceQuestionIds.value : fillQuestionIds.value
  for (const questionId of ids) {
    const rows = props.rows.filter((row) => (
      row.question_id === questionId && row.question_type === questionType
    ))
    const scores = distributedScores(score, rows.length)
    rows.forEach((row, index) => emit('edit', { row_id: row.row_id, score: scores[index] }))
  }
}

function isObjective(row: ConfigEditorRow): boolean {
  return row.response_mode === 'exact_objective' || objectiveQuestionTypes.has(row.question_type)
}

// 原卷分值核对（导入考试）：解答题判定点只读，步骤分在导入成绩时确定。
function scoreLocked(row: ConfigEditorRow): boolean {
  return props.originalScores && !['choice', 'fill_blank'].includes(row.question_type)
}

function groupLocked(group: { objective: boolean }): boolean {
  return props.originalScores && !group.objective
}

function groupTotal(group: { rows: ConfigEditorRow[]; objective?: boolean }): number | null {
  if (group.rows.some(row => row.score === null)) return group.objective ? null : group.rows[0]?.part_max_score ?? null
  return group.rows.reduce((sum, row) => sum + (row.score ?? 0), 0)
}

function groupHeaderMeta(group: { objective: boolean; rows: ConfigEditorRow[] }): string {
  const wholeQuestionGroup = group.rows.some(row => objectiveQuestionTypes.has(row.question_type))
  const count = wholeQuestionGroup
    ? `${new Set(group.rows.map(row => row.question_id)).size} 题`
    : group.objective ? `${group.rows.length} 个答案项`
      : props.originalScores ? `${group.rows.length} 个判定点` : `${group.rows.length} 个评分点`
  const total = groupTotal(group)
  const score = total === null ? '满分待确定' : `共 ${total} 分`
  return `${count} · ${score}`
}

// —— 解答题结构调整：题号级状态，挂在第一小问分组位置 ——
const solutionQuestionTypes = new Set(['proof', 'calculation', 'comprehensive'])
const structureCommandQuestionIds = computed(() => new Set(
  props.structureCommands.map((command) => command.question_id),
))
const blockedStructureQuestionIds = computed(() => new Set(props.structureBlockedQuestionIds))
const reviewStructureQuestionIds = computed(() => new Set(props.reviewQuestionIds))

const solutionGroups = computed(() => {
  const firstKeyByQuestion = new Map<string, string>()
  for (const group of scoringGroups.value) {
    const questionId = group.reference.question_id
    if (!solutionQuestionTypes.has(group.reference.question_type)) continue
    if (!firstKeyByQuestion.has(questionId)) firstKeyByQuestion.set(questionId, group.key)
  }
  return firstKeyByQuestion
})

function firstStructureGroupKey(questionId: string): string | null {
  return solutionGroups.value.get(questionId) ?? null
}

function isFirstStructureGroup(group: { key: string; reference: ConfigEditorRow }): boolean {
  return firstStructureGroupKey(group.reference.question_id) === group.key
}

const structureModeKey = computed(() => (
  props.structureQuestion ? firstStructureGroupKey(props.structureQuestion) : null
))

const previewStructureQuestionIds = computed(() => new Set(
  props.structureCommands
    .map((command) => command.question_id)
    .filter((questionId) => questionId !== props.structureQuestion),
))

function structureCommandFor(questionId: string) {
  return props.structureCommands.find((command) => command.question_id === questionId) ?? null
}

// 结构调整中或已有未保存结构命令的题：只保留第一小问分组，其余分组隐藏。
function groupSuppressedByStructure(group: { key: string; reference: ConfigEditorRow }): boolean {
  const questionId = group.reference.question_id
  if (!solutionQuestionTypes.has(group.reference.question_type)) return false
  const firstKey = firstStructureGroupKey(questionId)
  if (firstKey === null) return false
  if (props.structureQuestion === questionId) return group.key !== firstKey
  return previewStructureQuestionIds.value.has(questionId) && group.key !== firstKey
}

function previewCommandForGroup(group: { key: string; reference: ConfigEditorRow }) {
  const questionId = group.reference.question_id
  if (!previewStructureQuestionIds.value.has(questionId)) return null
  if (firstStructureGroupKey(questionId) !== group.key) return null
  return structureCommandFor(questionId)
}

function outlineScrollKey(group: { key: string; reference: ConfigEditorRow }): string {
  if (!groupSuppressedByStructure(group)) return group.key
  return firstStructureGroupKey(group.reference.question_id) ?? group.key
}

function outlineScoreText(group: { reference: ConfigEditorRow; rows: ConfigEditorRow[]; objective: boolean }): string {
  if (structureCommandQuestionIds.value.has(group.reference.question_id)) return '待保存'
  const total = groupTotal(group)
  return total === null ? '待确定' : `${total} 分`
}

const structureBlockedReason = '本题有未保存的达成规则或参考解答修改，请先保存评分依据再调整结构'

function structureButtonState(group: { reference: ConfigEditorRow }): { disabled: boolean; reason: string } {
  const questionId = group.reference.question_id
  if (props.disabled) return { disabled: true, reason: '当前有保存或任务进行中' }
  if (props.structureQuestion && props.structureQuestion !== questionId) {
    return { disabled: true, reason: `先应用或取消正在调整的 ${props.structureQuestion}` }
  }
  if (blockedStructureQuestionIds.value.has(questionId)) {
    return { disabled: true, reason: structureBlockedReason }
  }
  return { disabled: false, reason: '' }
}

function quickScoreEditable(row: ConfigEditorRow): boolean {
  return !props.disabled && !scoreLocked(row)
    && !structureCommandQuestionIds.value.has(row.question_id)
}

function rulesFoldSummary(row: ConfigEditorRow): string {
  const segments = ['达成规则']
  const equivalent = row.equivalent_rules?.length ?? 0
  const deduction = row.deduction_rules.length
  if (equivalent > 0) segments.push(`也算达成 ${equivalent} 条`)
  if (deduction > 0) segments.push(`不算达成 ${deduction} 条`)
  return segments.join(' · ')
}

function blurQuickScore(event: Event): void {
  (event.currentTarget as HTMLInputElement).blur()
}

const unknownQuestionNumbers = computed(() => {
  if (!props.originalScores) return []
  return [...new Set(props.rows.filter(row => row.score === null && row.question_max_score == null)
    .map(row => Number(row.question_id.replace(/^Q/i, ''))))]
    .filter(n => Number.isFinite(n)).sort((a, b) => a - b)
})

function compactPreview(value: string | readonly string[], fallback = '未填写'): string {
  const source = typeof value === 'string' ? value : value.join('\n')
  const compacted = source
    .replace(/\r\n?|\u2028|\u2029/g, '\n')
    .split(/\n+/)
    .map((part) => part.trim().replace(/^[；;]+|[；;]+$/g, ''))
    .filter(Boolean)
    .join('；')
    .replace(/[；;]+/g, '；')
    .replace(/[ \t]+/g, ' ')
    .trim()
  return compacted || fallback
}

function rowCard(rowId: string): HTMLElement | undefined {
  return [...(root.value?.querySelectorAll<HTMLElement>('[data-row-id]') ?? [])]
    .find((candidate) => candidate.dataset.rowId === rowId)
}

function openEditor(rowId: string): void {
  openedEditors.value.add(rowId)
  editingRowId.value = rowId
  void nextTick(() => {
    const card = rowCard(rowId)
    const target = card?.querySelector<HTMLElement>('[data-edit-field="core_goal"]')
      ?? card?.querySelector<HTMLElement>('[data-edit-field="score"]')
    target?.focus()
    if (target instanceof HTMLTextAreaElement) {
      target.setSelectionRange(target.value.length, target.value.length)
    }
  })
}

function closeEditor(rowId: string): void {
  const row = rowCard(rowId)
  const activeElement = document.activeElement
  if (activeElement instanceof HTMLElement && row?.contains(activeElement)) activeElement.blur()
  editingRowId.value = null
  void nextTick(() => row?.querySelector<HTMLButtonElement>('.rubric-unit-card__preview')?.focus())
}

const EDITOR_CONTROL_SELECTOR = 'input, textarea, select, button, a, [contenteditable]'
let editorPointerDownInControl = false

function editorPointerDown(event: PointerEvent): void {
  editorPointerDownInControl = event.target instanceof HTMLElement
    && event.target.closest(EDITOR_CONTROL_SELECTOR) !== null
}

function editorBlankClick(rowId: string, event: MouseEvent): void {
  const startedInControl = editorPointerDownInControl
  editorPointerDownInControl = false
  if (!(event.target instanceof HTMLElement)) return
  if (event.target.closest(EDITOR_CONTROL_SELECTOR)) return
  const label = event.target.closest('label')
  if (label?.querySelector('input[type="checkbox"], input[type="radio"]')) return
  if (startedInControl || window.getSelection()?.toString()) return
  event.preventDefault()
  closeEditor(rowId)
}

function editorId(index: string): string {
  return `rubric-unit-editor-${index}`
}

function validateScore(row: ConfigEditorRow, event: Event): number | null {
  const raw = (event.currentTarget as HTMLInputElement).value.trim()
  const value = Number(raw)
  if (!raw || !Number.isFinite(value)) {
    scoreErrors.value[row.row_id] = '请填写有效数字分值。'
    emit('validity', false)
    return null
  }
  delete scoreErrors.value[row.row_id]
  emit('validity', Object.keys(scoreErrors.value).length === 0)
  return value
}

function numberEdit(row: ConfigEditorRow, event: Event): void {
  scoreDrafts.value[row.row_id] = (event.currentTarget as HTMLInputElement).value
  const value = validateScore(row, event)
  if (value === null || value === row.score) return
  emit('edit', { row_id: row.row_id, score: value })
}

function textEdit(row: ConfigEditorRow, field: 'standard_answer', event: Event): void {
  emit('edit', { row_id: row.row_id, [field]: (event.currentTarget as HTMLTextAreaElement).value })
}

function acceptedEdit(row: ConfigEditorRow, event: Event): void {
  const accepted_answers = (event.currentTarget as HTMLTextAreaElement).value
    .split(/\r?\n/).map((answer) => answer.trim()).filter(Boolean)
  emit('edit', { row_id: row.row_id, accepted_answers })
}

function goalEditable(row: ConfigEditorRow): boolean {
  return row.step_id !== '整题' && row.step_id !== '未拆评分点'
}

function goalEdit(row: ConfigEditorRow, event: Event): void {
  const target = event.currentTarget as HTMLTextAreaElement
  if (event.type === 'input') goalDrafts.value[row.row_id] = target.value
  const goal = target.value.trim()
  if (!goal) {
    scoreErrors.value[`${row.row_id}:goal`] = '评分点不能为空。'
    emit('validity', false)
    return
  }
  delete scoreErrors.value[`${row.row_id}:goal`]
  emit('validity', Object.keys(scoreErrors.value).length === 0)
  if (goal === row.core_goal.trim()) return
  emit('edit', { row_id: row.row_id, core_goal: goal })
}

function listEdit(
  row: ConfigEditorRow,
  field: 'required_elements' | 'deduction_rules' | 'part_deduction_rules' | 'equivalent_rules',
  event: Event,
): void {
  const values = (event.currentTarget as HTMLTextAreaElement).value
    .split(/\r?\n/).map((value) => value.trim()).filter(Boolean)
  emit('edit', { row_id: row.row_id, [field]: values })
}

function policyNumberEdit(row: ConfigEditorRow, event: Event): void {
  const raw = (event.currentTarget as HTMLInputElement).value.trim()
  if (!raw) {
    delete scoreErrors.value[`${row.row_id}:policy`]
    emit('validity', Object.keys(scoreErrors.value).length === 0)
    emit('edit', { row_id: row.row_id, answer_only_max_score: null })
    return
  }
  const value = Number(raw)
  if (!Number.isFinite(value)) {
    scoreErrors.value[`${row.row_id}:policy`] = '请填写有效数字分值。'
    emit('validity', false)
    return
  }
  delete scoreErrors.value[`${row.row_id}:policy`]
  emit('validity', Object.keys(scoreErrors.value).length === 0)
  emit('edit', { row_id: row.row_id, answer_only_max_score: value })
}

function policyRequiredEdit(row: ConfigEditorRow, checked: boolean): void {
  emit('edit', { row_id: row.row_id,
    require_final_answer: checked })
}

function policyRuleEdit(row: ConfigEditorRow, event: Event): void {
  emit('edit', { row_id: row.row_id,
    final_answer_rule: (event.currentTarget as HTMLTextAreaElement).value })
}

type RenderedEditField = 'score' | 'core_goal' | 'standard_answer' | 'accepted_answers'
  | 'required_elements' | 'deduction_rules' | 'part_deduction_rules' | 'equivalent_rules'
  | 'answer_only_max_score' | 'require_final_answer' | 'final_answer_rule'

function fieldForIssue(issue: ConfigEditorIssue): RenderedEditField | null {
  if (issue.field === 'score') return 'score'
  if (issue.field === 'core_goal') return 'core_goal'
  if (issue.field === 'equivalent_rules') return 'equivalent_rules'
  if (issue.field === 'accepted_answers') return 'accepted_answers'
  if (issue.field === 'standard_answer') return 'standard_answer'
  if (issue.field === 'required_elements') return 'required_elements'
  if (issue.field === 'deduction_rules') return 'deduction_rules'
  if (issue.field === 'part_deduction_rules') return 'part_deduction_rules'
  if (issue.field === 'answer_only_max_score') return 'answer_only_max_score'
  if (issue.field === 'require_final_answer') return 'require_final_answer'
  if (issue.field === 'final_answer_rule') return 'final_answer_rule'
  return null
}

const firstRowFields = new Set<RenderedEditField>([
  'standard_answer',
  'accepted_answers',
  'part_deduction_rules',
  'answer_only_max_score',
  'require_final_answer',
  'final_answer_rule',
])

// —— 左侧大纲：分区导航与滚动高亮 ——
const issueRowIds = computed(() => new Set(
  props.issues.map((issue) => issue.row_id).filter((id): id is string => id !== null),
))
const activePartKey = ref('')
let outlineTargetKey: string | null = null

function partElements(): HTMLElement[] {
  return [...(root.value?.querySelectorAll<HTMLElement>('[data-part-key]') ?? [])]
}

function scrollToGroup(key: string): void {
  const target = partElements().find((el) => el.dataset.partKey === key)
  if (!target) return
  outlineTargetKey = key
  activePartKey.value = key
  target.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

function groupHasIssue(group: { rows: ConfigEditorRow[] }): boolean {
  return group.rows.some((row) => issueRowIds.value.has(row.row_id))
}

function updateActivePart(): void {
  if (outlineTargetKey !== null) return
  const elements = partElements()
  if (elements.length === 0) return
  const pageHeader = root.value?.closest('.session-config-view')?.querySelector('.page-header')
  const parentRect = scrollParent.value?.getBoundingClientRect()
  const visibleTop = (parentRect?.top ?? 0)
    + (pageHeader?.getBoundingClientRect().height ?? 0) + toolbarHeight.value
  const visibleBottom = parentRect?.bottom ?? window.innerHeight
  const visiblePart = elements.find((element) => {
    const rect = element.getBoundingClientRect()
    return rect.bottom > visibleTop && rect.top < visibleBottom
  })
  if (visiblePart) activePartKey.value = visiblePart.dataset.partKey ?? ''
}

function releaseOutlineTarget(): void {
  outlineTargetKey = null
}

useResizeObserver(toolbar, () => {
  toolbarHeight.value = toolbar.value?.getBoundingClientRect().height ?? 0
  updateActivePart()
})
useEventListener(scrollParent, 'scroll', updateActivePart, { passive: true })
useEventListener(scrollParent, 'scrollend', releaseOutlineTarget)
useEventListener(scrollParent, 'wheel', releaseOutlineTarget, { passive: true })
useEventListener(scrollParent, 'touchmove', releaseOutlineTarget, { passive: true })
useEventListener(scrollParent, 'pointerdown', (event) => {
  if (event.target === scrollParent.value) releaseOutlineTarget()
})
useEventListener(scrollParent, 'keydown', (event) => {
  if (event.target instanceof HTMLElement
    && event.target.closest('input, textarea, select, [contenteditable]')) return
  if (['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key)) {
    releaseOutlineTarget()
  }
})

onMounted(async () => {
  await nextTick()
  updateActivePart()
})
watch(scoringGroups, async () => {
  releaseOutlineTarget()
  await nextTick()
  updateActivePart()
})

async function focusIssue(issue: ConfigEditorIssue): Promise<void> {
  if (issue.row_id === null) return
  const field = fieldForIssue(issue)
  if (field === null) return
  const issueRow = props.rows.find((candidate) => candidate.row_id === issue.row_id)
  const targetRowId = firstRowFields.has(field) && issueRow && !firstRowIds.value.has(issue.row_id)
    ? props.rows.find((candidate) => candidate.question_id === issueRow.question_id
      && candidate.part_id === issueRow.part_id)?.row_id ?? issue.row_id
    : issue.row_id
  openedEditors.value.add(targetRowId)
  editingRowId.value = targetRowId
  await nextTick()
  const common = firstRowFields.has(field)
    ? [...(root.value?.querySelectorAll<HTMLElement>('[data-common-row-id]') ?? [])]
      .find((candidate) => candidate.dataset.commonRowId === targetRowId)
    : undefined
  const row = common ?? [...(root.value?.querySelectorAll<HTMLElement>('[data-row-id]') ?? [])]
    .find((candidate) => candidate.dataset.rowId === targetRowId)
  const target = [...(row?.querySelectorAll<HTMLElement>('[data-edit-field]') ?? [])]
    .find((candidate) => candidate.dataset.editField === field)
  for (let parent = target?.parentElement; parent; parent = parent.parentElement) {
    if (parent instanceof HTMLDetailsElement) parent.open = true
  }
  releaseOutlineTarget()
  target?.focus()
  target?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
}
</script>

<template>
  <section
    ref="root"
    class="rubric-ledger"
    :style="{ '--rubric-toolbar-height': `${toolbarHeight}px` }"
    aria-labelledby="rubric-ledger-title"
  >
    <div class="rubric-ledger__layout">
      <nav class="rubric-ledger__outline" aria-label="评分结构大纲">
        <button
          v-for="group in scoringGroups"
          :key="group.key"
          type="button"
          :class="{ 'is-active': activePartKey === group.key }"
          @click="scrollToGroup(outlineScrollKey(group))"
        >
          <span class="rubric-ledger__outline-title">{{ group.title }}</span>
          <span
            v-if="groupHasIssue(group)"
            class="rubric-ledger__outline-dot"
            title="有需核对项"
            aria-label="有需核对项"
          >●</span>
          <span class="rubric-ledger__outline-score">
            {{ outlineScoreText(group) }}
          </span>
        </button>
      </nav>
      <div class="rubric-ledger__main">
    <header ref="toolbar" class="rubric-ledger__toolbar">
      <h2 id="rubric-ledger-title" tabindex="-1">{{ originalScores ? '原卷分值' : '本场赋分' }}</h2>
      <strong
        class="rubric-ledger__total"
        :class="{ 'rubric-ledger__total--warning': totalWarning }"
      >{{ totalScore === null ? `总分待确定 · ${unknownQuestionNumbers.length} 题满分未定` : `总分 ${totalScore} 分` }}</strong>
      <p v-if="originalScores && unknownQuestionNumbers.length" class="rubric-ledger__import-note">
        第 {{ unknownQuestionNumbers.join('、') }} 题原卷未标注分值，导入成绩时按成绩表均分与得分率推算，并与原卷大题合计核对；推算不出的题由你填写。
      </p>
      <div class="rubric-ledger__bulk-scores" aria-label="统一修改客观题分值">
        <label>
          <span>选择题每题</span>
          <input class="app-input" v-model.number="choiceScore" aria-label="选择题每题分值" type="number" step="any" :disabled="disabled || choiceQuestionIds.length === 0">
          <AppButton type="button" :disabled="disabled || choiceQuestionIds.length === 0 || !Number.isFinite(choiceScore)" variant="secondary" size="small" @click="applyBulkScore('choice', choiceScore)">
            应用到 {{ choiceQuestionIds.length }} 题
          </AppButton>
        </label>
        <label>
          <span>填空题每题总分</span>
          <input class="app-input" v-model.number="fillQuestionScore" aria-label="填空题每题总分" type="number" step="any" :disabled="disabled || fillQuestionIds.length === 0">
          <AppButton type="button" :disabled="disabled || fillQuestionIds.length === 0 || !Number.isFinite(fillQuestionScore)" variant="secondary" size="small" @click="applyBulkScore('fill_blank', fillQuestionScore)">
            应用到 {{ fillQuestionIds.length }} 题
          </AppButton>
        </label>
      </div>
      <details v-if="warningIssues.length" class="rubric-ledger__issues-toggle">
        <summary>{{ warningIssues.length }} 项请核对（不影响人工保存）</summary>
        <div class="rubric-ledger__issues rubric-ledger__issues--warning" role="status">
          <button
            v-for="issue in warningIssues"
            :key="`${issue.code}:${issue.row_id}:${issue.field}`"
            type="button"
            :data-issue-row-id="issue.row_id ?? undefined"
            :data-issue-field="issue.field"
            @click="focusIssue(issue)"
          >{{ issue.message }}</button>
        </div>
      </details>
    </header>

    <div v-if="blockingIssues.length" class="rubric-ledger__issues rubric-ledger__issues--blocking" role="alert">
      <strong>保存检查提示</strong>
      <button
        v-for="issue in blockingIssues"
        :key="`${issue.code}:${issue.row_id}:${issue.field}`"
        type="button"
        :data-issue-row-id="issue.row_id ?? undefined"
        :data-issue-field="issue.field"
        @click="focusIssue(issue)"
      >{{ issue.message }}</button>
      <div
        v-if="showRegenerationActions"
        class="rubric-ledger__regeneration"
        aria-label="重新生成评分依据"
      >
        <div>
          <strong>如果问题来自 AI 生成结果</strong>
          <p>只重新分析被拦题目；正式版本保留到新版本完整成功。操作会调用模型并可能产生费用。</p>
        </div>
        <div class="rubric-ledger__regeneration-actions">
          <AppButton
            type="button"
            name="重新分析被拦题目"
            :disabled="disabled || regenerationBusy || !canRegenerateBatched"
            variant="secondary" size="small" @click="emit('regenerate')"
          >{{ batchedButtonLabel }}</AppButton>
        </div>
        <p
          v-if="!canRegenerateBatched"
          class="rubric-ledger__regeneration-note"
        >当前没有可重新分析的来源题目，请先修正总分或重新核对来源试卷。</p>
        <p v-if="regenerationMessage" class="rubric-ledger__regeneration-note" role="status">
          {{ regenerationMessage }}
        </p>
        <p v-if="regenerationError" class="rubric-ledger__regeneration-error">
          {{ regenerationError }}
        </p>
      </div>
    </div>

    <div class="rubric-ledger__cards" aria-label="评分依据评分点卡片">
      <section v-for="group in scoringGroups" :key="group.key" class="rubric-part" :class="{ 'rubric-part--objective': group.objective, 'rubric-part--structure': structureModeKey === group.key || Boolean(previewCommandForGroup(group)) }" :aria-label="`${group.title}评分标准`" :data-part-key="group.key" v-show="!groupSuppressedByStructure(group)">
        <template v-if="structureModeKey === group.key">
          <header class="rubric-part__heading">
            <h3>{{ structureQuestion }}</h3>
            <span v-if="reviewStructureQuestionIds.has(structureQuestion)" class="rubric-part__review-tag">需重新确认结构</span>
          </header>
          <slot name="structure" :question-id="structureQuestion" />
        </template>
        <template v-else-if="previewCommandForGroup(group)">
          <header class="rubric-part__heading">
            <h3>{{ group.reference.question_id }}</h3>
            <span class="rubric-part__structure-pending">结构已改，待保存</span>
            <span v-if="reviewStructureQuestionIds.has(group.reference.question_id)" class="rubric-part__review-tag">需重新确认结构</span>
          </header>
          <div class="rubric-part__structure-preview">
            <div v-for="(part, partIndex) in previewCommandForGroup(group)?.parts ?? []" :key="part.part_id" class="rubric-part__structure-part">
              <strong>第 {{ partIndex + 1 }} 小问</strong>
              <ul class="rubric-part__structure-steps">
                <li v-for="step in part.steps" :key="step.step_id">
                  <strong>{{ step.step_id }}</strong>
                  <QuestionHtmlBlock :text="step.core_goal" inline />
                  <span class="rubric-part__structure-score">{{ step.score }} 分</span>
                </li>
              </ul>
            </div>
          </div>
          <div class="rubric-part__structure-actions">
            <AppButton
              type="button"
              size="small"
              variant="secondary"
              :disabled="structureButtonState(group).disabled"
              :title="structureButtonState(group).reason || undefined"
              @click="emit('update:structureQuestion', group.reference.question_id)"
            >继续调整</AppButton>
            <AppButton
              type="button"
              size="small"
              variant="ghost"
              :disabled="disabled"
              :title="disabled ? '当前有保存或任务进行中' : undefined"
              @click="emit('revert-structure', group.reference.question_id)"
            >撤销本题结构修改</AppButton>
          </div>
        </template>
        <template v-else>
        <header class="rubric-part__heading">
          <h3>{{ group.title }}</h3>
          <span>{{ groupHeaderMeta(group) }}</span>
          <span v-if="!group.objective && !groupLocked(group)" class="rubric-part__mode">
            {{ requiresProcess(group.reference) ? '按完成程度给分' : group.reference.response_mode === 'visual_construction' ? '按作图成果给分' : '按项给分' }}
          </span>
          <AppButton
            v-if="structureEditable && isFirstStructureGroup(group)"
            type="button"
            size="small"
            variant="ghost"
            class="rubric-part__structure-button"
            :disabled="structureButtonState(group).disabled"
            :title="structureButtonState(group).reason || undefined"
            @click="emit('update:structureQuestion', group.reference.question_id)"
          >调整 {{ group.reference.question_id }} 结构</AppButton>
          <span
            v-if="structureEditable && isFirstStructureGroup(group) && blockedStructureQuestionIds.has(group.reference.question_id)"
            class="rubric-part__structure-reason"
          >{{ structureBlockedReason }}</span>
        </header>
        <div v-if="group.objective" class="rubric-part__rules">
          <strong>答对得满分，答错得 0 分</strong><span>接受等价答案，不要求过程。</span>
        </div>
        <details v-else class="rubric-part__reference" @toggle="toggleReference(group.key, $event)">
          <summary>参考解答与补充规则</summary>
          <div v-if="!groupLocked(group)" class="rubric-part__rules">
            <template v-if="requiresProcess(group.reference)">
              <strong>按完成程度给整数分</strong>
              <span>完整或等价完成得本块满分；部分完成保留有效成果，同一错误不重复扣分。</span>
              <span class="rubric-part__answer-cap">本小问只有正确答案、无有效过程：{{ group.reference.answer_only_max_score ?? 1 }} 分</span>
              <span>有有效过程或已完成的独立求值目标时，按对应块给分。</span>
            </template>
            <template v-else><strong>{{ group.reference.response_mode === 'visual_construction' ? '按作图成果评分' : '各答案项分别给分' }}</strong><span>不套用“仅答案 1 分”的过程题规则。</span></template>
            <span>{{ group.rows.every(row => row.allow_alternative_methods !== false) ? '允许其他正确解法。' : '部分评分块限定方法，同一方法的等价表达仍可得分。' }}</span>
          </div>
          <template v-if="openReferences.has(group.key)">
            <div v-if="group.reference.standard_answer"><strong>{{ group.rows.some(item => item.answer_kind === 'conditions') ? '参考解答与示例答案' : '参考解答' }}</strong><QuestionHtmlBlock :text="group.reference.standard_answer" /></div>
            <QuestionHtmlBlock v-for="rule in group.reference.part_deduction_rules" :key="rule" :text="rule" />
            <QuestionHtmlBlock v-if="group.reference.require_final_answer" :text="group.reference.final_answer_rule ?? ''" />
          </template>
          <details v-if="!groupLocked(group)" class="rubric-part__common-editor" :data-common-row-id="group.reference.row_id">
            <summary>编辑参考解答与小问规则</summary>
            <div class="rubric-unit-card__fields">
              <label>
                <span>{{ group.rows.some(item => item.answer_kind === 'conditions') ? '参考解答与示例答案' : '标准答案' }}</span>
                <textarea class="app-input"
                  rows="3"
                  data-edit-field="standard_answer"
                  :aria-label="`${identity(group.reference)} 标准答案`"
                  :value="group.reference.standard_answer"
                  :disabled="disabled"
                  @input="textEdit(group.reference, 'standard_answer', $event)"
                  @change="textEdit(group.reference, 'standard_answer', $event)"
                />
              </label>
              <label>
                <span>等价答案（每行一个）</span>
                <textarea class="app-input"
                  rows="3"
                  data-edit-field="accepted_answers"
                  :aria-label="`${identity(group.reference)} 等价答案`"
                  :value="group.reference.accepted_answers.join('\n')"
                  :disabled="disabled"
                  @change="acceptedEdit(group.reference, $event)"
                />
              </label>
              <label>
                <span>小问统一扣分规则</span>
                <textarea class="app-input"
                  rows="3"
                  data-edit-field="part_deduction_rules"
                  :aria-label="`${group.reference.question_id} ${group.reference.part_id} 小问统一扣分规则`"
                  :value="group.reference.part_deduction_rules.join('\n')"
                  :disabled="disabled"
                  @change="listEdit(group.reference, 'part_deduction_rules', $event)"
                />
              </label>
            </div>
            <div class="rubric-ledger__policy">
              <div class="rubric-ledger__policy-heading">
                <strong>评分单元策略</strong>
                <span>{{ isObjective(group.reference) ? '客观判定 · 答案正确得满分' : requiresProcess(group.reference) ? '过程评分 · 按目标给整数部分分' : '成果评分 · 按实际完成情况给分' }}</span>
                <span v-if="group.reference.match_rule">{{ group.reference.match_rule }}</span>
              </div>
              <TCheckbox class="rubric-ledger__policy-check" data-edit-field="require_final_answer" :aria-label="`${group.reference.question_id} ${group.reference.part_id} 要求最终答案`" :checked="group.reference.require_final_answer === true" :disabled="disabled" @change="checked => policyRequiredEdit(group.reference, checked)">

                要求最终答案
              </TCheckbox>
              <label v-if="requiresProcess(group.reference)">
                <span>仅答案最高分</span>
                <input class="app-input"
                  type="number"
                  step="any"
                  data-edit-field="answer_only_max_score"
                  :aria-label="`${group.reference.question_id} ${group.reference.part_id} 仅答案最高分`"
                  :value="group.reference.answer_only_max_score ?? ''"
                  :aria-invalid="scoreErrors[`${group.reference.row_id}:policy`] ? 'true' : 'false'"
                  :disabled="disabled"
                  @change="policyNumberEdit(group.reference, $event)"
                >
                <small v-if="scoreErrors[`${group.reference.row_id}:policy`]" class="rubric-ledger__field-error" role="alert">
                  {{ scoreErrors[`${group.reference.row_id}:policy`] }}
                </small>
              </label>
              <label class="rubric-ledger__policy-rule">
                <span>最终答案规则</span>
                <textarea class="app-input"
                  rows="2"
                  data-edit-field="final_answer_rule"
                  :aria-label="`${group.reference.question_id} ${group.reference.part_id} 最终答案规则`"
                  :value="group.reference.final_answer_rule"
                  :disabled="disabled"
                  @change="policyRuleEdit(group.reference, $event)"
                />
              </label>
            </div>
          </details>
        </details>
        <div class="rubric-part__steps">
      <div class="rubric-part__col-head" aria-hidden="true">
        <span>{{ group.objective ? '题号' : '步骤' }}</span>
        <span>评分点</span>
        <span v-if="group.objective">标准答案</span>
        <span v-if="group.objective">接受答案</span>
        <span v-if="group.objective">也算达成</span>
        <span v-if="!groupLocked(group)">分值</span>
      </div>
      <article
        v-for="row in group.rows"
        :key="row.row_id"
        class="rubric-unit-card"
        :class="{
          'rubric-unit-card--objective': isObjective(row),
          'rubric-unit-card--editing': editingRowId === row.row_id,
        }"
        :data-row-id="row.row_id"
      >
        <div v-show="editingRowId !== row.row_id" class="rubric-unit-card__preview-wrap">
        <button
          type="button"
          class="rubric-unit-card__preview"
          :aria-controls="editorId(row.row_id)"
          aria-expanded="false"
          :aria-label="`${identity(row)}，${row.score === null ? '分值待确定' : `${row.score} 分`}，${disabled || scoreLocked(row) ? '点击查看' : '点击编辑'}`"
          @click="openEditor(row.row_id)"
        >
          <span class="rubric-unit-card__preview-header">
            <span class="rubric-unit-card__identity">
              <strong>{{ group.objective ? row.question_id : row.step_id }}</strong>
            </span>
            <span class="rubric-unit-card__goal" :title="compactPreview(row.core_goal, '未提供评分点')">
              <QuestionHtmlBlock :text="row.core_goal || '未提供评分点'" inline typeset-text />
            </span>
            <span v-if="row.answer_kind === 'conditions'" class="rubric-unit-card__answer-kind">按条件判对</span>
            <span
              v-if="!group.objective && row.required_elements.length"
              class="rubric-unit-card__preview-conditions"
              :title="compactPreview(row.required_elements)"
            >{{ row.answer_kind === 'conditions' ? '判对条件' : '怎样算达成' }}：<QuestionHtmlBlock :text="compactPreview(row.required_elements)" inline /></span>
            <span
              v-if="!group.objective && ((row.equivalent_rules?.length ?? 0) > 0 || row.deduction_rules.length > 0)"
              class="rubric-unit-card__preview-counts"
            ><span v-if="row.equivalent_rules?.length">也算达成 {{ row.equivalent_rules.length }} 条</span><span v-if="row.deduction_rules.length">不算达成 {{ row.deduction_rules.length }} 条</span></span>
          </span>
          <span v-if="group.objective" class="rubric-unit-card__preview-fields">
            <span
              v-if="group.objective && firstRowIds.has(row.row_id)"
              class="rubric-unit-card__preview-field rubric-field--answer"
            >
              <span class="sr-only">标准答案</span>
              <QuestionHtmlBlock :title="compactPreview(row.standard_answer)" :text="compactPreview(row.standard_answer)" inline />
            </span>
            <span class="rubric-unit-card__preview-field rubric-field--required">
              <span class="sr-only">{{ group.objective ? '接受答案' : '得分依据' }}</span>
              <span :title="compactPreview(row.required_elements)">
                <QuestionHtmlBlock :text="compactPreview(row.required_elements)" inline />
              </span>
            </span>
            <span
              v-if="row.equivalent_rules?.length"
              class="rubric-unit-card__preview-field rubric-field--equiv"
            >
              <span class="sr-only">也算达成</span>
              <span :title="compactPreview(row.equivalent_rules ?? [])">
                <QuestionHtmlBlock :text="compactPreview(row.equivalent_rules ?? [])" inline />
              </span>
            </span>
          </span>
        </button>
        <span v-if="quickScoreEditable(row)" class="rubric-unit-card__quick-score">
          <span v-if="!group.objective" class="rubric-unit-card__quick-score-max">最高</span>
          <span class="rubric-unit-card__quick-score-field">
            <input class="app-input"
              type="number"
              step="any"
              :aria-label="`${identity(row)} 分值（快速修改）`"
              :value="scoreDrafts[row.row_id] ?? row.score"
              :aria-invalid="scoreErrors[row.row_id] ? 'true' : 'false'"
              @input="numberEdit(row, $event)"
              @change="numberEdit(row, $event)"
              @keydown.enter.prevent="blurQuickScore"
            >
            <small v-if="scoreErrors[row.row_id]" class="rubric-ledger__field-error" role="alert">
              {{ scoreErrors[row.row_id] }}
            </small>
          </span>
        </span>
        <strong v-else-if="!scoreLocked(row) || group.objective" class="rubric-unit-card__score-badge">{{ row.score === null ? '待确定' : `${group.objective ? '' : '最高 '}${row.score} 分` }}</strong>
        </div>

        <section
          v-show="editingRowId === row.row_id"
          :id="editorId(row.row_id)"
          class="rubric-unit-card__editor"
          :aria-label="`${identity(row)} 编辑区`"
          @keydown.esc.stop="closeEditor(row.row_id)"
          @pointerdown="editorPointerDown"
          @click="editorBlankClick(row.row_id, $event)"
        >
          <template v-if="openedEditors.has(row.row_id)">
          <header class="rubric-unit-card__editor-header">
            <span class="rubric-unit-card__identity">
              <strong>{{ group.objective ? row.question_id : row.step_id }}</strong>
              <span>{{ row.part_label }}</span>
            </span>
            <label v-if="goalEditable(row)" class="rubric-unit-card__goal rubric-unit-card__goal--edit">
              <span class="sr-only">评分点</span>
              <textarea class="app-input"
                rows="1"
                data-edit-field="core_goal"
                :aria-label="`${identity(row)} 评分点`"
                :value="goalDrafts[row.row_id] ?? row.core_goal"
                :aria-invalid="scoreErrors[`${row.row_id}:goal`] ? 'true' : 'false'"
                :disabled="disabled || scoreLocked(row)"
                @input="goalEdit(row, $event)"
                @change="goalEdit(row, $event)"
              />
              <small v-if="scoreErrors[`${row.row_id}:goal`]" class="rubric-ledger__field-error" role="alert">
                {{ scoreErrors[`${row.row_id}:goal`] }}
              </small>
            </label>
            <span v-else class="rubric-unit-card__goal" :title="compactPreview(row.core_goal, '未提供评分点')">
              <QuestionHtmlBlock :text="row.core_goal || '未提供评分点'" inline typeset-text />
            </span>
            <label v-if="!scoreLocked(row) || group.objective" class="rubric-unit-card__score">
              <span>分值</span>
              <input class="app-input"
                type="number"
                step="any"
                data-edit-field="score"
                :aria-label="`${identity(row)} 分值`"
                :value="scoreDrafts[row.row_id] ?? row.score"
                :aria-invalid="scoreErrors[row.row_id] ? 'true' : 'false'"
                :disabled="disabled || scoreLocked(row)"
                @input="numberEdit(row, $event)"
                @change="numberEdit(row, $event)"
              >
              <small v-if="scoreErrors[row.row_id]" class="rubric-ledger__field-error" role="alert">
                {{ scoreErrors[row.row_id] }}
              </small>
            </label>
            <span class="rubric-unit-card__collapse-hint" aria-hidden="true">点击空白处收起 · Esc</span>
          </header>

          <p v-if="row.answer_kind === 'conditions'" class="rubric-unit-card__answer-note">按条件判对，参考答案只是示例。满足全部条件即可得分。</p>
          <div class="rubric-unit-card__fields">
            <label v-if="group.objective && firstRowIds.has(row.row_id)">
              <span>{{ row.answer_kind === 'conditions' ? '参考答案示例' : '标准答案' }}</span>
              <textarea class="app-input"
                rows="3"
                data-edit-field="standard_answer"
                :aria-label="`${identity(row)} 标准答案`"
                :value="row.standard_answer"
                :disabled="disabled || scoreLocked(row)"
                @input="textEdit(row, 'standard_answer', $event)"
                @change="textEdit(row, 'standard_answer', $event)"
              />
            </label>
            <component
              :is="isObjective(row) ? 'div' : 'details'"
              class="rubric-unit-card__rules-fold"
              :class="{ 'rubric-unit-card__rules-fold--flat': isObjective(row) }"
            >
              <summary v-if="!isObjective(row)">{{ rulesFoldSummary(row) }}</summary>
            <label>
              <span>{{ row.answer_kind === 'conditions' ? '判对条件' : '怎样算达成' }}</span>
              <textarea class="app-input"
                rows="2"
                data-edit-field="required_elements"
                :aria-label="`${identity(row)} ${row.answer_kind === 'conditions' ? '判对条件' : '怎样算达成'}`"
                placeholder="卷面上写出什么就算做到这一步"
                :value="row.required_elements.join('\n')"
                :disabled="disabled || scoreLocked(row)"
                @change="listEdit(row, 'required_elements', $event)"
              />
            </label>
            <label>
              <span>也算达成</span>
              <textarea class="app-input"
                rows="2"
                data-edit-field="equivalent_rules"
                :aria-label="`${identity(row)} 也算达成`"
                placeholder="其他也给分的写法，每行一条"
                :value="(row.equivalent_rules ?? []).join('\n')"
                :disabled="disabled || scoreLocked(row)"
                @change="listEdit(row, 'equivalent_rules', $event)"
              />
            </label>
            <label>
              <span>不算达成</span>
              <textarea class="app-input"
                rows="2"
                data-edit-field="deduction_rules"
                :aria-label="`${identity(row)} 不算达成`"
                placeholder="看起来像但不给分的写法，每行一条"
                :value="row.deduction_rules.join('\n')"
                :disabled="disabled || scoreLocked(row)"
                @change="listEdit(row, 'deduction_rules', $event)"
              />
            </label>
            </component>
            <label v-if="group.objective && firstRowIds.has(row.row_id)">
              <span>等价答案（每行一个）</span>
              <textarea class="app-input"
                rows="3"
                data-edit-field="accepted_answers"
                :aria-label="`${identity(row)} 等价答案`"
                :value="row.accepted_answers.join('\n')"
                :disabled="disabled || scoreLocked(row)"
                @change="acceptedEdit(row, $event)"
              />
            </label>
            <label v-if="group.objective && firstRowIds.has(row.row_id)">
              <span>小问统一扣分规则</span>
              <textarea class="app-input"
                rows="3"
                data-edit-field="part_deduction_rules"
                :aria-label="`${row.question_id} ${row.part_id} 小问统一扣分规则`"
                :value="row.part_deduction_rules.join('\n')"
                :disabled="disabled || scoreLocked(row)"
                @change="listEdit(row, 'part_deduction_rules', $event)"
              />
            </label>
          </div>

          <div v-if="group.objective && firstRowIds.has(row.row_id)" class="rubric-ledger__policy">
            <div class="rubric-ledger__policy-heading">
              <strong>评分单元策略</strong>
              <span>{{ isObjective(row) ? '客观判定 · 答案正确得满分' : requiresProcess(row) ? '过程评分 · 按目标给整数部分分' : '成果评分 · 按实际完成情况给分' }}</span>
              <span v-if="row.match_rule">{{ row.match_rule }}</span>
            </div>
            <TCheckbox class="rubric-ledger__policy-check" data-edit-field="require_final_answer" :aria-label="`${row.question_id} ${row.part_id} 要求最终答案`" :checked="row.require_final_answer === true" :disabled="disabled || scoreLocked(row)" @change="checked => policyRequiredEdit(row, checked)">

              要求最终答案
            </TCheckbox>
            <label v-if="requiresProcess(row)">
              <span>仅答案最高分</span>
              <input class="app-input"
                type="number"
                step="any"
                data-edit-field="answer_only_max_score"
                :aria-label="`${row.question_id} ${row.part_id} 仅答案最高分`"
                :value="row.answer_only_max_score ?? ''"
                :aria-invalid="scoreErrors[`${row.row_id}:policy`] ? 'true' : 'false'"
                :disabled="disabled || scoreLocked(row)"
                @change="policyNumberEdit(row, $event)"
              >
              <small v-if="scoreErrors[`${row.row_id}:policy`]" class="rubric-ledger__field-error" role="alert">
                {{ scoreErrors[`${row.row_id}:policy`] }}
              </small>
            </label>
            <label class="rubric-ledger__policy-rule">
              <span>最终答案规则</span>
              <textarea class="app-input"
                rows="2"
                data-edit-field="final_answer_rule"
                :aria-label="`${row.question_id} ${row.part_id} 最终答案规则`"
                :value="row.final_answer_rule"
                :disabled="disabled || scoreLocked(row)"
                @change="policyRuleEdit(row, $event)"
              />
            </label>
          </div>
          </template>
        </section>
      </article>
        </div>
        </template>
      </section>
    </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.rubric-part__reference summary {
  scroll-margin-block-start: calc(var(--config-page-header-height, 0px) + var(--rubric-toolbar-height, 0px) + var(--space-3));
}
</style>
