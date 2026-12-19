<script setup lang="ts">
import { Check, ChevronRight, CircleCheck, CircleX, FileText, ListChecks, Pencil } from '@lucide/vue'
import { PopoverClose, PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import AppButton from '../design-system/AppButton.vue'
import ScoreInput from './ScoreInput.vue'
import { rubricSummary } from './rubric-summary'
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useEventListener, useMediaQuery, useResizeObserver } from '@vueuse/core'

import type { ConfigEditorCommand, ConfigEditorEdit, ConfigEditorIssue, ConfigEditorRow, EquationPolicy } from '../../api/config-workspace'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'

const props = withDefaults(defineProps<{
  rows: ConfigEditorRow[]
  revision?: string
  takingNotes?: boolean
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
  canPreview?: boolean
  modifiedRowIds?: ReadonlySet<string>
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
  annotate: [row: ConfigEditorRow]
  annotateGroup: [row: ConfigEditorRow]
  edit: [edit: ConfigEditorEdit]
  validity: [valid: boolean]
  regenerate: []
  'update:structureQuestion': [questionId: string]
  'revert-structure': [questionId: string]
  preview: [questionId: string]
}>()
defineSlots<{
  toolbar?(): unknown
  notes?(): unknown
  margin?(props: { row: ConfigEditorRow }): unknown
  groupAction?(props: { row: ConfigEditorRow; objective: boolean }): unknown
  outline?(props: { row: ConfigEditorRow }): unknown
  structure(props: { questionId: string }): unknown
}>()
const root = ref<HTMLElement | null>(null)
const toolbar = ref<HTMLElement | null>(null)
const toolbarHeight = ref(0)
const detailPanel = ref<HTMLElement | null>(null)
const detailHeading = ref<HTMLElement | null>(null)
const detailBody = ref<HTMLElement | null>(null)
const detailSelection = ref<{ groupKey: string; rowId: string | null } | null>(null)
const detailEditing = ref(false)
const pinned = useMediaQuery('(min-width: 901px)')
const rulesEnabled = ref(true)
const showRules = computed(() => !props.originalScores && rulesEnabled.value)
const showBulk = ref(false)
const activePartKey = ref('')
const invalidScores = ref<Record<string, string>>({})
const scrollParent = computed(() => root.value?.closest<HTMLElement>('.main-workspace') ?? null)
const scoreErrors = ref<Record<string, string>>({})
const goalDrafts = ref<Record<string, string>>({})
watch(() => props.rows, () => {
  for (const rowId of Object.keys(goalDrafts.value)) {
    if (!scoreErrors.value[`${rowId}:goal`]) delete goalDrafts.value[rowId]
  }
})
const choiceScore = ref<number | null>(null)
const fillQuestionScore = ref<number | null>(null)
const lastBulkEdit = ref<{ label: string; before: ConfigEditorEdit[] } | null>(null)
watch(() => props.revision, () => {
  lastBulkEdit.value = null
  scoreErrors.value = {}
  invalidScores.value = {}
  goalDrafts.value = {}
  emit('validity', true)
})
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
    code, message, severity: 'warning', row_id: rowId, field: 'score',
  })
  if (totalWarning.value) warn('manual_total_score', `当前总分为 ${props.totalScore} 分，与自动配分的 100 分不同`)
  const questions = new Map<string, ConfigEditorRow[]>()
  for (const row of props.rows) questions.set(row.question_id, [...(questions.get(row.question_id) ?? []), row])
  const objectiveScores = new Map<string, Set<number>>()
  for (const [id, rows] of questions) {
    const score = rows.reduce((sum, row) => sum + (row.score ?? 0), 0)
    const parts = new Map<string, number>()
    for (const row of rows) parts.set(row.part_id, (parts.get(row.part_id) ?? 0) + (row.score ?? 0))
    const large = rows.find(row => (parts.get(row.part_id) ?? 0) > 18)
    if (large) warn(`manual_question_score:${id}`, `${id} 有单个作答任务超过 18 分，请核对`, large.row_id)
    if (rows.length >= 10 && rows.every(row => row.score === 1)) {
      warn(`manual_step_floor:${id}`, `${id} 的 ${rows.length} 个评分点各占 1 分，请核对是否拆得过细`, rows[0]!.row_id)
    }
    if (rows.some(row => row.score !== null && (row.score < 0 || !Number.isInteger(row.score)))) {
      warn(`manual_step_score:${id}`, `${id} 含小数或负数分值，超出自动配分的非负整数规则`, rows[0]!.row_id)
    }
    if (objectiveQuestionTypes.has(rows[0]!.question_type) || rows[0]!.question_type === 'multi_choice') {
      const type = rows[0]!.question_type === 'fill_blank' ? `fill_blank/${parts.size}` : rows[0]!.question_type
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
const partRows = computed(() => {
  const first = new Map<string, string>()
  const multiple = new Set<string>()
  for (const row of props.rows) {
    const partKey = `${row.question_id}\u0000${row.part_id}`
    const firstId = first.get(partKey)
    if (firstId === undefined) first.set(partKey, row.row_id)
    else multiple.add(firstId)
  }
  return { first: new Set(first.values()), multiple }
})
const firstRowIds = computed(() => partRows.value.first)
function summary(row: ConfigEditorRow) {
  const first = firstRowIds.value.has(row.row_id)
  const single = first && !partRows.value.multiple.has(row.row_id)
  const forms = first ? distinctAcceptedAnswers(row.accepted_answers, row.standard_answer) : []
  return rubricSummary(row, isObjective(row), single, forms)
}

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
  return [...groups.values()].map(group => {
    const previews = group.rows.map(row => ({ row, rules: summary(row) }))
    return {
      ...group, previews,
      showGoal: !group.objective || previews.some(({ rules }) => rules.goal),
      showAccepted: group.objective && previews.some(({ rules }) => rules.required.length),
      showEquivalent: group.objective && previews.some(({ rules }) => rules.equivalent.length),
      hasConditions: group.rows.some(row => row.answer_kind === 'conditions'),
    }
  })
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
  return [...new Set([row.question_id, row.part_id, row.step_id])].join(' ')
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
  if (rawScore === null || !Number.isFinite(rawScore) || props.disabled) return
  const ids = questionType === 'choice' ? choiceQuestionIds.value : fillQuestionIds.value
  const before: ConfigEditorEdit[] = []
  for (const questionId of ids) {
    const rows = props.rows.filter((row) => (
      row.question_id === questionId && row.question_type === questionType
    ))
    const scores = distributedScores(rawScore, rows.length)
    rows.forEach((row, index) => {
      delete scoreErrors.value[row.row_id]
      delete invalidScores.value[row.row_id]
      if (row.score === scores[index]) return
      before.push({ row_id: row.row_id, score: row.score })
      emit('edit', { row_id: row.row_id, score: scores[index] })
    })
  }
  emit('validity', Object.keys(scoreErrors.value).length === 0)
  const label = `${ids.length} 道${questionType === 'choice' ? '选择题' : '填空题'}每题 ${rawScore} 分`
  lastBulkEdit.value = { label: before.length ? `已调整为${label}` : `${label}，无需调整`, before }
}

function undoBulkScore(): void {
  if (props.disabled || !lastBulkEdit.value) return
  for (const edit of lastBulkEdit.value.before) emit('edit', edit)
  lastBulkEdit.value = null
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
  const total = groupTotal(group)
  if (!group.objective && !props.originalScores) return total === null ? '满分待确定' : `${total} 分`
  const wholeQuestionGroup = group.rows.some(row => objectiveQuestionTypes.has(row.question_type))
  const count = wholeQuestionGroup
    ? `${new Set(group.rows.map(row => row.question_id)).size} 题`
    : group.objective ? `${group.rows.length} 个答案项` : `${group.rows.length} 个判定点`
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

// 没有手动选择时，常驻栏跟随当前大纲，选择评分点只更新内容。
const selectedDetail = computed(() => {
  if (detailSelection.value || !pinned.value) return detailSelection.value
  const groups = scoringGroups.value
  const group = groups.find(item => item.key === activePartKey.value) ?? groups[0]
  return group?.rows[0] ? { groupKey: group.key, rowId: group.rows[0].row_id } : null
})

const detail = computed(() => {
  const selection = selectedDetail.value
  if (!selection) return null
  const group = scoringGroups.value.find(candidate => candidate.key === selection.groupKey)
  if (!group || group.key === structureModeKey.value || groupSuppressedByStructure(group) || previewCommandForGroup(group)) return null
  if (selection.rowId === null) return { group, row: null }
  const row = group.rows.find(candidate => candidate.row_id === selection.rowId)
  return row ? { group, row } : null
})

const detailTitle = computed(() => {
  const selected = detail.value
  if (!selected) return '规则详情'
  const { group, row } = selected
  if (!row) return group.title
  const title = group.objective ? partTitle(row) : group.title
  return row.step_id === '整题' ? title : `${title} · ${row.step_id}`
})

const detailQuestionId = computed(() => detail.value?.row?.question_id ?? detail.value?.group.reference.question_id)

const detailWritable = computed(() => {
  const selected = detail.value
  return Boolean(selected && (selected.row ? !scoreLocked(selected.row) : !groupLocked(selected.group)))
})

const commonDetailRow = computed(() => {
  const selected = detail.value
  if (!selected) return null
  if (!selected.row) return selected.group.reference
  return selected.group.objective && firstRowIds.value.has(selected.row.row_id) ? selected.row : null
})

const detailUsesConditions = computed(() => {
  const selected = detail.value
  return selected?.row ? selected.row.answer_kind === 'conditions'
    : selected?.group.rows.some(row => row.answer_kind === 'conditions') ?? false
})

const detailRules = computed(() => {
  const common = commonDetailRow.value
  const row = detail.value?.row
  const sections: { label: string; items: string[]; kind?: 'required' | 'equivalent' | 'excluded' }[] = []
  if (common) {
    const commonRules = summary(common)
    const answerLabel = isObjective(common) ? '标准答案' : '参考解答'
    sections.push(
      { label: detailUsesConditions.value ? '参考解答与示例答案' : answerLabel, items: [common.standard_answer ?? ''] },
      { label: '等价答案', items: commonRules.accepted },
      { label: '作答要求', items: [common.match_rule] },
      { label: '小问统一扣分规则', items: commonRules.policy },
      { label: '最终答案规则', items: !common.equation_policy && common.require_final_answer ? [common.final_answer_rule ?? ''] : [] },
    )
  }
  if (row) {
    const rules = summary(row)
    sections.push(
      { label: detailUsesConditions.value ? '判对条件' : '达成规则', items: rules.required, kind: 'required' },
      { label: '也算达成', items: rules.equivalent, kind: 'equivalent' },
      { label: '不算达成', items: rules.excluded, kind: 'excluded' },
    )
  }
  return sections.filter(section => section.items.some(item => item.trim()))
})

watch(detail, (selected) => {
  if (selected) return
  detailSelection.value = null
  detailEditing.value = false
})

function advanceScore(event: KeyboardEvent): void {
  const current = event.currentTarget as HTMLInputElement
  if (current.getAttribute('aria-invalid') === 'true') return
  const controls = Array.from(root.value?.querySelectorAll<HTMLInputElement>('input.rubric-unit-card__score') ?? [])
  const next = controls[controls.indexOf(current) + (event.shiftKey ? -1 : 1)]
  if (!next) return current.blur()
  next.focus({ preventScroll: true })
  next.select()
  next.scrollIntoView({ block: 'nearest' })
}

const unknownQuestionNumbers = computed(() => {
  if (!props.originalScores) return []
  return [...new Set(props.rows.filter(row => row.score === null && row.question_max_score == null)
    .map(row => Number(row.question_id.replace(/^Q/i, ''))))]
    .filter(n => Number.isFinite(n)).sort((a, b) => a - b)
})

function compactPreview(value: string | readonly string[], fallback = '未填写'): string {
  const source = typeof value === 'string' ? rubricMath(value) : value.map(rubricMath).join('\n')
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

function detailSelected(groupKey: string, rowId: string | null): boolean {
  return selectedDetail.value?.groupKey === groupKey && selectedDetail.value.rowId === rowId
}

function finishDetailField(): void {
  const active = document.activeElement
  if (active instanceof HTMLElement && detailBody.value?.contains(active) && active.matches('input, textarea')) {
    active.blur()
  }
}

function selectDetail(groupKey: string, rowId: string | null, editing = false): void {
  finishDetailField()
  detailSelection.value = { groupKey, rowId }
  detailEditing.value = editing
  void nextTick(() => {
    if (detailBody.value) detailBody.value.scrollTop = 0
  })
}

async function toggleDetail(groupKey: string, rowId: string | null, event: MouseEvent): Promise<void> {
  if (detailSelection.value && detailSelected(groupKey, rowId)) {
    if (pinned.value) {
      if (!event.detail) detailHeading.value?.focus({ preventScroll: true })
      return
    }
    closeDetail()
    return
  }
  selectDetail(groupKey, rowId)
  if (event.detail === 0) {
    await nextTick()
    detailHeading.value?.focus({ preventScroll: true })
  }
}

function closeDetail(restoreFocus = false): void {
  const selection = selectedDetail.value
  if (!selection) return
  finishDetailField()
  detailSelection.value = null
  detailEditing.value = false
  if (restoreFocus) {
    const trigger = selection.rowId === null
      ? partElement(selection.groupKey)?.querySelector<HTMLElement>('.rubric-part__reference')
      : rowCard(selection.rowId)?.querySelector<HTMLElement>('.rubric-unit-card__preview')
    trigger?.focus({ preventScroll: true })
  }
}

async function toggleDetailEditing(): Promise<void> {
  if (selectedDetail.value) detailSelection.value = selectedDetail.value
  finishDetailField()
  detailEditing.value = !detailEditing.value
  if (!detailEditing.value) return
  await nextTick()
  detailBody.value?.querySelector('textarea')?.focus()
}

function numberEdit(row: ConfigEditorRow, value: number | null, raw: string, policy = false): void {
  const key = policy ? `${row.row_id}:policy` : row.row_id
  if (value === null && !(policy && raw === '')) {
    invalidScores.value[key] = raw
    scoreErrors.value[key] = '请填写有效数字分值。'
    emit('validity', false)
    return
  }
  delete invalidScores.value[key]
  delete scoreErrors.value[key]
  emit('validity', Object.keys(scoreErrors.value).length === 0)
  if (policy) {
    if (row.answer_only_max_score !== value) emit('edit', { row_id: row.row_id, answer_only_max_score: value })
  } else if (value !== null && row.score !== value) {
    if (lastBulkEdit.value?.before.some(edit => edit.row_id === row.row_id)) lastBulkEdit.value = null
    emit('edit', { row_id: row.row_id, score: value })
  }
}

function textEdit(row: ConfigEditorRow, field: 'standard_answer', event: Event): void {
  emit('edit', { row_id: row.row_id, [field]: (event.currentTarget as HTMLTextAreaElement).value })
}

function flattenCases(text: string): string {
  return text.replace(/\\begin\{cases\}[\s\S]*?\\end\{cases\}/g, formula => formula.replace(/\r?\n/g, ' '))
}

function rubricMath(text: string): string {
  const flattened = flattenCases(text).trim()
  return /^\\begin\{cases\}.*\\end\{cases\}$/.test(flattened) ? '$' + flattened + '$' : flattened
}

function distinctAcceptedAnswers(answers: string[], standard: string | null | undefined): string[] {
  function key(text: string): string {
    return text.replace(/[\uFF01-\uFF5E]/g, char => String.fromCharCode(char.charCodeAt(0) - 0xfee0))
      .trim().replace(/^\$\$?|\$\$?$|^\\[([]|\\[)\]]$/g, '').replace(/\s+/g, '')
  }
  const seen = new Set([key(standard ?? '')])
  return answers.map(answer => flattenCases(answer).trim()).filter(answer => {
    const normalized = key(answer)
    if (seen.has(normalized)) return false
    seen.add(normalized)
    return true
  })
}

function acceptedEdit(row: ConfigEditorRow, event: Event): void {
  const typed = flattenCases((event.currentTarget as HTMLTextAreaElement).value)
  const accepted_answers = distinctAcceptedAnswers(typed.split(/\r?\n/), row.standard_answer)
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

const equationKinds = {
  general: '过程评分',
  application: '实际应用题',
  values: '只求变量值',
  plans: '整数方案与最优化',
  system: '解方程组计算题',
}

const equationOptions = [
  { key: 'require_setup', label: '说明自设未知数的含义', hint: '题面已给或跨问沿用免重设。未说明扣 1 分。' },
  { key: 'require_conclusion', label: '写出实际结论', hint: '只在结果算对后检查。缺答或对象写反扣 1 分，写反时提示复核。' },
  { key: 'require_calculation', label: '展示关键求解过程', hint: '不勾选时，常规联立求解可直接写“解得”。' },
  { key: 'require_selection', label: '说明整数解筛选依据', hint: '不勾选时，列全即可。要求择优时仍须比较。' },
  { key: 'require_verification', label: '验根或检验实际意义', hint: '漏验、未排增根或未舍去不合题意的解扣 1 分，已有独立评分点时不重复扣。' },
] as const

// 历史小问只在首次操作时写入策略，打开编辑页不会改变原卷规则。
const editablePolicy = computed<EquationPolicy | null>(() => {
  const row = commonDetailRow.value
  if (!row || row.response_mode !== 'process_required' || !requiresProcess(row)) return null
  return row.equation_policy ?? {
    kind: 'general', require_setup: false, require_conclusion: row.require_final_answer === true,
    require_calculation: true, require_selection: false, require_verification: false,
  }
})
const equationSummary = computed(() => {
  const rule = commonDetailRow.value?.equation_policy
  if (!rule) return []
  const lines = [
    rule.require_setup ? '自设变量须说明含义，缺少扣 1 分。' : '不单独检查设元。',
    rule.require_conclusion ? '仅算对结果后检查实际结论，缺答或对象写反扣 1 分。' : '无需另写答句。',
    rule.require_calculation ? '须展示关键求解过程。' : '常规联立求解可直接写“解得”。',
  ]
  if (rule.require_verification) lines.push('须验根或检验实际意义，漏验扣 1 分，已扣步骤分时不重复扣。')
  if (rule.kind === 'plans' || rule.require_selection) lines.push(rule.require_selection ? '须说明整数方案的筛选依据。' : '列全即可省略筛选过程。要求择优时仍须比较。')
  return lines
})

function editEquation(row: ConfigEditorRow, key: Exclude<keyof EquationPolicy, 'kind'>, checked: boolean): void {
  const policy = editablePolicy.value
  if (policy) emit('edit', { row_id: row.row_id, equation_policy: { ...policy, [key]: checked } })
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
const outline = ref<HTMLElement | null>(null)
let outlineTargetKey: string | null = null

watch(activePartKey, () => {
  const pane = outline.value
  const active = pane?.querySelector<HTMLElement>('.is-active')
  if (!pane || !active) return
  const bounds = pane.getBoundingClientRect()
  const row = active.getBoundingClientRect()
  if (row.top < bounds.top) pane.scrollTop -= bounds.top - row.top
  else if (row.bottom > bounds.bottom) pane.scrollTop += row.bottom - bounds.bottom
}, { flush: 'post' })

function navigateOutline(event: KeyboardEvent): void {
  if (event.altKey || event.ctrlKey || event.metaKey || event.isComposing) return
  const buttons = Array.from(outline.value?.querySelectorAll('button') ?? [])
  const index = buttons.indexOf(event.target as HTMLButtonElement)
  if (index < 0) return
  const destination = { Home: 0, End: buttons.length - 1, ArrowDown: index + 1, ArrowUp: index - 1 }
  if (!Object.prototype.hasOwnProperty.call(destination, event.key)) return
  event.preventDefault()
  event.stopPropagation()
  const button = buttons[destination[event.key as keyof typeof destination]]
  button?.focus({ preventScroll: true })
  button?.click()
}

function partElements(): HTMLElement[] {
  return [...(root.value?.querySelectorAll<HTMLElement>('[data-part-key]') ?? [])]
}

function partElement(key: string): HTMLElement | undefined {
  return partElements().find(element => element.dataset.partKey === key)
}

function scrollToGroup(key: string): void {
  const target = partElement(key)
  if (!target) return
  outlineTargetKey = key
  activePartKey.value = key
  target.scrollIntoView({ behavior: 'instant', block: 'start' })
}

function jumpToPart(key: string): void {
  const group = scoringGroups.value.find(item => item.key === key)
  if (pinned.value && group?.rows[0]) selectDetail(key, group.rows[0].row_id)
  scrollToGroup(key)
}

async function focusQuestion(id: string): Promise<void> {
  const group = scoringGroups.value.find(item => item.rows.some(row => row.question_id === id))
  const row = group?.rows.find(item => item.question_id === id)
  if (!group || !row) return
  const key = outlineScrollKey(group)
  if (pinned.value) selectDetail(key, row.row_id)
  else closeDetail()
  toolbarHeight.value = toolbar.value?.offsetHeight ?? 0
  await nextTick()
  scrollToGroup(key)
  const card = rowCard(row.row_id)
  if (group.objective && row !== group.reference) card?.scrollIntoView({ block: 'start', behavior: 'instant' })
  card?.querySelector<HTMLElement>('.rubric-unit-card__preview')?.focus({ preventScroll: true })
}

async function openQuestionStructure(questionId: string): Promise<void> {
  finishDetailField()
  if (detail.value?.group.reference.question_id !== questionId) closeDetail()
  emit('update:structureQuestion', questionId)
  await nextTick()
  const key = structureModeKey.value
  if (key === null) return
  scrollToGroup(key)
  partElement(key)?.querySelector<HTMLElement>('.scoring-unit-editor__header h3')?.focus({ preventScroll: true })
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
  if (!toolbar.value?.offsetHeight) return
  toolbarHeight.value = toolbar.value.offsetHeight
  updateActivePart()
})
useEventListener(scrollParent, 'scroll', updateActivePart, { passive: true })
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
  await nextTick()
  if (outlineTargetKey !== null && !partElement(outlineTargetKey)) releaseOutlineTarget()
  updateActivePart()
})

async function focusIssue(issue: ConfigEditorIssue): Promise<void> {
  if (issue.row_id === null) return
  const field = fieldForIssue(issue)
  if (field === null) return
  await focusField(issue.row_id, field)
}

function focusInvalidField(): void {
  for (const { row_id: id } of props.rows) {
    if (scoreErrors.value[id]) return void focusField(id, 'score')
    if (scoreErrors.value[`${id}:goal`]) return void focusField(id, 'core_goal')
    if (scoreErrors.value[`${id}:policy`]) return void focusField(id, 'answer_only_max_score')
  }
}

defineExpose({ focusInvalidField, focusQuestion, detailQuestionId })

async function focusField(rowId: string, field: RenderedEditField): Promise<void> {
  const issueRow = props.rows.find((candidate) => candidate.row_id === rowId)
  if (!issueRow) return
  const partField = firstRowFields.has(field)
  const targetRow = partField && !firstRowIds.value.has(issueRow.row_id)
    ? props.rows.find((candidate) => candidate.question_id === issueRow.question_id
      && candidate.part_id === issueRow.part_id) ?? issueRow
    : issueRow
  const group = scoringGroups.value.find(candidate => candidate.rows.includes(targetRow))
  if (!group) return
  scrollToGroup(outlineScrollKey(group))
  if (field !== 'score') {
    const referenceField = partField && !group.objective
    selectDetail(group.key, referenceField ? null : targetRow.row_id, !scoreLocked(targetRow))
  }
  await nextTick()
  const scope = field === 'score' ? rowCard(targetRow.row_id) : detailPanel.value
  const control = scope?.querySelector<HTMLElement>(`[data-edit-field="${field}"]`)
  const target = control?.querySelector('input') ?? control
  target?.focus()
  target?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
}

const warningToFocus = ref<ConfigEditorIssue | null>(null)

function selectWarning(issue: ConfigEditorIssue): void {
  warningToFocus.value = issue
}

function focusSelectedWarning(): void {
  const issue = warningToFocus.value
  warningToFocus.value = null
  if (issue) void focusIssue(issue)
}
</script>

<template>
  <section
    ref="root"
    class="rubric-ledger"
    :class="{ 'rubric-ledger--rules': showRules, 'rubric-ledger--bulk': showBulk }"
    :style="{ '--rubric-toolbar-height': `${toolbarHeight}px` }"
    aria-labelledby="rubric-ledger-title"
  >
    <div class="rubric-ledger__layout">
      <nav ref="outline" class="rubric-ledger__outline" aria-label="评分结构大纲" @keydown="navigateOutline">
        <button
          v-for="group in scoringGroups"
          :key="group.key"
          type="button"
          class="app-choice-mark"
          :class="{ 'is-active': activePartKey === group.key }"
          :aria-current="activePartKey === group.key ? 'location' : undefined"
          :title="group.title"
          @click="jumpToPart(outlineScrollKey(group))"
        >
          <span class="rubric-ledger__outline-title">{{ group.title }}</span>
          <span
            v-if="groupHasIssue(group)"
            class="rubric-ledger__outline-dot"
            title="有需核对项"
            aria-label="有需核对项"
          >●</span>
          <slot name="outline" :row="group.reference" />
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
      <span v-if="totalWarning && totalScore !== null" class="score-total-hint" role="status">
        比 100 分{{ totalScore > 100 ? '多' : '少' }} {{ +Math.abs(totalScore - 100).toFixed(6) }} 分，可继续
      </span>
      <slot name="toolbar" />
      <div class="rubric-ledger__tools">
        <label v-if="!originalScores && solutionGroups.size" title="在表格中同时浏览各评分点的达成规则">
          <input v-model="rulesEnabled" type="checkbox">达成规则
        </label>
        <AppButton v-if="choiceQuestionIds.length || fillQuestionIds.length" class="rubric-ledger__bulk-toggle"
          variant="disclosure" size="small" :aria-expanded="showBulk" @click="showBulk = !showBulk">统一赋分</AppButton>
      </div>
      <PopoverRoot v-if="warningIssues.length">
        <PopoverTrigger as-child>
          <AppButton variant="disclosure" size="small" class="rubric-ledger__warning-trigger app-notice-trigger" data-tone="warning">
            {{ warningIssues.length }} 项请核对（不影响人工保存）
          </AppButton>
        </PopoverTrigger>
        <PopoverPortal>
          <PopoverContent class="rubric-ledger__warnings app-notice-detail fx-popover" data-tone="warning"
            align="start" :side-offset="6" :collision-padding="12" @close-auto-focus="focusSelectedWarning">
            <ul>
              <li v-for="issue in warningIssues" :key="`${issue.code}:${issue.row_id}:${issue.field}`">
                <PopoverClose v-if="issue.row_id !== null && fieldForIssue(issue)" as-child>
                  <button type="button" :data-issue-row-id="issue.row_id" :data-issue-field="issue.field"
                    @click="selectWarning(issue)">
                    <span>{{ issue.message }}</span>
                    <ChevronRight :size="14" aria-hidden="true" />
                  </button>
                </PopoverClose>
                <p v-else>{{ issue.message }}</p>
              </li>
            </ul>
          </PopoverContent>
        </PopoverPortal>
      </PopoverRoot>
      <p v-if="originalScores && unknownQuestionNumbers.length" class="rubric-ledger__import-note">
        第 {{ unknownQuestionNumbers.join('、') }} 题原卷未标注分值，导入成绩时按成绩表均分与得分率推算，并与原卷大题合计核对；推算不出的题由你填写。
      </p>
      <div v-if="choiceQuestionIds.length || fillQuestionIds.length" class="rubric-ledger__bulk-scores" aria-label="统一修改客观题分值">
        <label v-if="choiceQuestionIds.length">
          <span>选择题每题</span>
          <ScoreInput v-model="choiceScore" aria-label="选择题每题分值" :disabled="disabled || choiceQuestionIds.length === 0" />
          <AppButton type="button" :disabled="disabled || choiceQuestionIds.length === 0 || !Number.isFinite(choiceScore)" variant="secondary" size="small" @click="applyBulkScore('choice', choiceScore)">
            应用到 {{ choiceQuestionIds.length }} 题
          </AppButton>
        </label>
        <label v-if="fillQuestionIds.length">
          <span>填空题每题总分</span>
          <ScoreInput v-model="fillQuestionScore" aria-label="填空题每题总分" :disabled="disabled || fillQuestionIds.length === 0" />
          <AppButton type="button" :disabled="disabled || fillQuestionIds.length === 0 || !Number.isFinite(fillQuestionScore)" variant="secondary" size="small" @click="applyBulkScore('fill_blank', fillQuestionScore)">
            应用到 {{ fillQuestionIds.length }} 题
          </AppButton>
        </label>
      </div>
      <div v-if="lastBulkEdit" class="rubric-ledger__bulk-result" role="status">
        {{ lastBulkEdit.label }}
        <AppButton v-if="lastBulkEdit.before.length" variant="ghost" size="small"
          :disabled="disabled" @click="undoBulkScore">撤销统一赋分</AppButton>
      </div>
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

    <div class="rubric-ledger__review">
    <div class="rubric-ledger__cards" aria-label="评分依据评分点卡片">
      <section v-for="group in scoringGroups" :key="group.key" class="rubric-part" :class="{ 'rubric-part--objective': group.objective, 'rubric-part--structure': structureModeKey === group.key || Boolean(previewCommandForGroup(group)) }" :aria-label="`${group.title}评分标准`" :data-part-key="group.key" v-show="!groupSuppressedByStructure(group)">
        <template v-if="structureModeKey === group.key">
          <header v-if="reviewStructureQuestionIds.has(structureQuestion)" class="rubric-part__heading">
            <span class="rubric-part__review-tag">需重新确认结构</span>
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
              @click="openQuestionStructure(group.reference.question_id)"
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
        <header class="rubric-part__heading question-heading">
          <h3 class="question-number">{{ group.title }}</h3>
          <span class="rubric-part__total">{{ groupHeaderMeta(group) }}</span>
          <slot name="groupAction" :row="group.reference" :objective="group.objective" />
          <span v-if="!group.objective && !groupLocked(group) && (group.reference.equation_policy || !requiresProcess(group.reference))" class="rubric-part__mode">
            {{ group.reference.equation_policy ? equationKinds[group.reference.equation_policy.kind] : group.reference.response_mode === 'visual_construction' ? '按作图成果给分' : '按项给分' }}
          </span>
          <AppButton v-if="!group.objective && canPreview" class="rubric-part__paper"
            size="small" variant="ghost" :aria-label="`查看 ${group.title} 题面`"
            @click="emit('preview', group.reference.question_id)"><FileText :size="14" aria-hidden="true" />题面</AppButton>
          <AppButton
            v-if="structureEditable && solutionQuestionTypes.has(group.reference.question_type)"
            type="button"
            size="small"
            variant="secondary"
            class="rubric-part__structure-button"
            :aria-label="`${group.title} 调整结构`"
            :disabled="structureButtonState(group).disabled"
            :title="structureButtonState(group).reason || undefined"
            @click="openQuestionStructure(group.reference.question_id)"
          >调整结构</AppButton>
          <span
            v-if="structureEditable && solutionQuestionTypes.has(group.reference.question_type) && blockedStructureQuestionIds.has(group.reference.question_id)"
            class="rubric-part__structure-reason"
          >{{ structureBlockedReason }}</span>
        </header>
        <div v-if="group.objective" class="rubric-part__rules">
          <template v-if="group.reference.question_type === 'choice'">只选正确选项得满分，其余得 0 分。</template>
          <template v-else>答对得满分，答错得 0 分。接受等价答案，无需过程。</template>
        </div>
        <button
          v-else
          type="button"
          class="rubric-part__reference app-disclosure app-disclosure--row"
          aria-controls="rubric-detail"
          aria-label="参考解答与补充规则"
          :aria-expanded="detailSelected(group.key, null)"
          @click="takingNotes ? emit('annotateGroup', group.reference) : toggleDetail(group.key, null, $event)"
          @keydown.esc.stop="closeDetail()"
        >
          <ChevronRight class="rubric-detail-chevron" :size="14" aria-hidden="true" />
          <span class="rubric-part__reference-label">参考解答</span>
          <span v-if="group.reference.standard_answer" class="rubric-part__answer">
            <QuestionHtmlBlock :text="rubricMath(group.reference.standard_answer)" inline wrap typeset-text />
          </span>
        </button>
        <div class="rubric-part__steps" :class="{ 'has-goal': group.showGoal, 'has-accepted': group.showAccepted, 'has-equivalent': group.showEquivalent }">
      <div class="rubric-part__col-head" aria-hidden="true">
        <span>{{ group.objective ? '题号' : '步骤' }}</span>
        <span v-if="group.showGoal">评分点</span>
        <span v-if="!group.objective && showRules" class="rubric-part__rule-title">达成规则</span>
        <span v-if="group.objective">{{ group.hasConditions ? '答案' : '标准答案' }}</span>
        <span v-if="group.showAccepted">判对条件</span>
        <span v-if="group.showEquivalent">也算达成</span>
        <span v-if="!groupLocked(group)" class="rubric-part__score-label">分值</span>
      </div>
      <article v-for="{ row, rules } in group.previews" :key="row.row_id"
        class="rubric-unit-card"
        :class="{ 'rubric-unit-card--editing': detailEditing && detailSelected(group.key, row.row_id),
          'rubric-unit-card--modified': modifiedRowIds?.has(row.row_id) }"
        :data-row-id="row.row_id"
      >
        <button
          type="button"
          class="rubric-unit-card__preview app-disclosure app-disclosure--row"
          aria-controls="rubric-detail"
          :aria-expanded="detailSelected(group.key, row.row_id)"
          :aria-label="`${identity(row)} ${compactPreview(rules.goal || row.standard_answer, '未提供评分点')}`"
          @click="takingNotes ? emit('annotate', row) : toggleDetail(group.key, row.row_id, $event)"
          @keydown.esc.stop="closeDetail()"
        >
          <ChevronRight class="rubric-detail-chevron" :size="14" aria-hidden="true" />
          <strong class="rubric-unit-card__identity">{{ group.objective ? row.question_id : row.step_id }}</strong>
          <span v-if="rules.goal" class="rubric-unit-card__goal" :title="rules.goal">
            <QuestionHtmlBlock :text="rules.goal" inline :wrap="!group.objective" typeset-text />
            <span v-if="row.answer_kind === 'conditions' && (!group.objective || !firstRowIds.has(row.row_id))" class="rubric-unit-card__answer-kind">按条件判对</span>
          </span>
          <span v-if="!group.objective && showRules" class="rubric-unit-card__rule">
            <QuestionHtmlBlock v-if="rules.required.length" :text="compactPreview(rules.required)" inline wrap typeset-text />
            <span v-else>同评分点</span>
          </span>
          <span v-if="group.objective" class="rubric-unit-card__preview-fields">
            <span
              v-if="group.objective && firstRowIds.has(row.row_id)"
              class="rubric-unit-card__preview-field rubric-field--answer"
            >
              <span v-if="row.answer_kind === 'conditions'">示例 </span>
              <span v-else class="sr-only">标准答案</span>
              <QuestionHtmlBlock :title="compactPreview(row.standard_answer)" :text="compactPreview(row.standard_answer)" inline />
            </span>
            <span v-if="rules.required.length" class="rubric-unit-card__preview-field rubric-field--required">
              <span class="sr-only">判对条件</span>
              <QuestionHtmlBlock :title="compactPreview(rules.required)" :text="compactPreview(rules.required)" inline />
            </span>
            <span
              v-if="rules.equivalent.length"
              class="rubric-unit-card__preview-field rubric-field--equiv"
            >
              <span class="sr-only">也算达成</span>
              <QuestionHtmlBlock :title="compactPreview(rules.equivalent)" :text="compactPreview(rules.equivalent)" inline />
            </span>
          </span>
        </button>
        <slot name="margin" :row="row" />
        <ScoreInput v-if="quickScoreEditable(row)" class="rubric-unit-card__score"
          :key="revision"
          :invalid-draft="invalidScores[row.row_id]"
          data-edit-field="score"
          :aria-label="`${identity(row)} 分值（快速修改）`"
          :model-value="row.score"
          :aria-invalid="scoreErrors[row.row_id] ? 'true' : 'false'"
          :aria-describedby="scoreErrors[row.row_id] ? `rubric-score-error-${row.row_id}` : undefined"
          @update:model-value="(value, raw) => numberEdit(row, value, raw)"
          @focus="pinned && selectDetail(group.key, row.row_id)"
          title="回车到下一项，Shift + 回车到上一项"
          @keydown.enter.prevent="advanceScore"
        />
        <strong v-else-if="!scoreLocked(row) || group.objective" class="rubric-unit-card__score-badge">{{ row.score === null ? '待确定' : `${row.score} 分` }}</strong>
        <small v-if="quickScoreEditable(row) && scoreErrors[row.row_id]" class="rubric-ledger__field-error rubric-unit-card__error"
          :id="`rubric-score-error-${row.row_id}`" role="alert"
        >{{ scoreErrors[row.row_id] }}</small>
      </article>
        </div>
        </template>
      </section>
    </div>

    <slot v-if="takingNotes" name="notes" />
    <aside v-else
      id="rubric-detail"
      ref="detailPanel"
      class="rubric-ledger__detail"
      aria-labelledby="rubric-detail-title"
      @keydown.esc.stop="closeDetail(true)"
    >
      <header class="rubric-detail__header">
        <h3 id="rubric-detail-title" class="question-number" ref="detailHeading" tabindex="-1">{{ detailTitle }}</h3>
        <AppButton v-if="detailQuestionId && canPreview" size="small" variant="ghost"
          @click="emit('preview', detailQuestionId)"><FileText :size="14" aria-hidden="true" />题面</AppButton>
        <AppButton
          v-if="detail && detailWritable"
          type="button"
          size="small"
          :variant="detailEditing ? 'primary' : 'secondary'"
          :aria-label="detailEditing ? '完成编辑' : detail.row ? '编辑评分点与达成规则' : '编辑参考解答与小问规则'"
          :disabled="disabled && !detailEditing"
          @click="toggleDetailEditing"
        >
          <Check v-if="detailEditing" :size="14" aria-hidden="true" />
          <Pencil v-else :size="14" aria-hidden="true" />
          {{ detailEditing ? '完成编辑' : '编辑' }}
        </AppButton>
        <AppButton :aria-expanded="true" v-if="detail && !pinned" type="button" size="small" variant="disclosure" @click="closeDetail(true)">收起</AppButton>
      </header>
      <Transition name="fx-disclosure" :css="!pinned">
        <p v-if="!detail" class="rubric-detail__empty">
          {{ structureQuestion ? '调整好步骤和分值后，先应用本题修改，再保存评分依据。' : '选择参考解答或评分点查看。分值框按回车跳到下一项，Shift + 回车返回上一项。' }}
        </p>
        <div v-else :key="detail.row?.row_id ?? detail.group.key" ref="detailBody" class="rubric-detail__body">
          <QuestionHtmlBlock
            v-if="detail.row && summary(detail.row).goal && (!detailEditing || !goalEditable(detail.row))"
            class="rubric-detail__goal"
            :text="summary(detail.row).goal"
            typeset-text
          />
          <p v-if="detail.row && detailUsesConditions" class="rubric-detail__condition">
            满足全部条件即可得分，参考答案仅为示例。
          </p>

          <div v-if="detailEditing && detailWritable" class="rubric-detail__fields">
            <label v-if="detail.row && goalEditable(detail.row)">
              <span>评分点</span>
              <textarea class="app-input" rows="2"
                data-edit-field="core_goal"
                :aria-label="`${identity(detail.row)} 评分点`"
                :value="goalDrafts[detail.row.row_id] ?? detail.row.core_goal"
                :aria-invalid="scoreErrors[`${detail.row.row_id}:goal`] ? 'true' : 'false'"
                :disabled="disabled"
                @input="goalEdit(detail.row, $event)"
                @change="goalEdit(detail.row, $event)"
              />
              <small v-if="scoreErrors[`${detail.row.row_id}:goal`]" class="rubric-ledger__field-error" role="alert">
                {{ scoreErrors[`${detail.row.row_id}:goal`] }}
              </small>
            </label>
            <label v-if="commonDetailRow">
              <span>{{ detailUsesConditions ? '参考解答与示例答案' : '标准答案' }}</span>
              <textarea class="app-input" rows="3"
                data-edit-field="standard_answer"
                :aria-label="`${identity(commonDetailRow)} 标准答案`"
                :value="commonDetailRow.standard_answer"
                :disabled="disabled"
                @input="textEdit(commonDetailRow, 'standard_answer', $event)"
                @change="textEdit(commonDetailRow, 'standard_answer', $event)"
              />
            </label>
            <template v-if="detail.row">
              <label>
                <span>{{ detailUsesConditions ? '判对条件' : '怎样算达成' }}</span>
                <textarea class="app-input" rows="2"
                  data-edit-field="required_elements"
                  :aria-label="`${identity(detail.row)} ${detailUsesConditions ? '判对条件' : '怎样算达成'}`"
                  placeholder="卷面上写出什么就算做到这一步"
                  :value="detail.row.required_elements.join('\n')"
                  :disabled="disabled"
                  @change="listEdit(detail.row, 'required_elements', $event)"
                />
              </label>
              <label>
                <span>也算达成</span>
                <textarea class="app-input" rows="2"
                  data-edit-field="equivalent_rules"
                  :aria-label="`${identity(detail.row)} 也算达成`"
                  placeholder="其他也给分的写法，每行一条"
                  :value="(detail.row.equivalent_rules ?? []).join('\n')"
                  :disabled="disabled"
                  @change="listEdit(detail.row, 'equivalent_rules', $event)"
                />
              </label>
              <label>
                <span>不算达成</span>
                <textarea class="app-input" rows="2"
                  data-edit-field="deduction_rules"
                  :aria-label="`${identity(detail.row)} 不算达成`"
                  placeholder="看起来像但不给分的写法，每行一条"
                  :value="detail.row.deduction_rules.join('\n')"
                  :disabled="disabled"
                  @change="listEdit(detail.row, 'deduction_rules', $event)"
                />
              </label>
            </template>
            <template v-if="commonDetailRow">
              <label>
                <span>等价答案（每行一个）</span>
                <textarea class="app-input" rows="3"
                  data-edit-field="accepted_answers"
                  :aria-label="`${identity(commonDetailRow)} 等价答案`"
                  :value="distinctAcceptedAnswers(commonDetailRow.accepted_answers, commonDetailRow.standard_answer).join('\n')"
                  :disabled="disabled"
                  @change="acceptedEdit(commonDetailRow, $event)"
                />
              </label>
              <label>
                <span>小问统一扣分规则</span>
                <textarea class="app-input" rows="3"
                  data-edit-field="part_deduction_rules"
                  :aria-label="`${commonDetailRow.question_id} ${commonDetailRow.part_id} 小问统一扣分规则`"
                  :value="commonDetailRow.part_deduction_rules.join('\n')"
                  :disabled="disabled"
                  @change="listEdit(commonDetailRow, 'part_deduction_rules', $event)"
                />
              </label>
              <div class="rubric-ledger__policy">
                <div class="rubric-ledger__policy-heading">
                  <strong>评分单元策略</strong>
                  <span>{{ isObjective(commonDetailRow) ? '客观判定 · 答案正确得满分' : requiresProcess(commonDetailRow) ? '过程评分 · 按目标给整数部分分' : '成果评分 · 按实际完成情况给分' }}</span>
                  <span v-if="commonDetailRow.match_rule">{{ commonDetailRow.match_rule }}</span>
                </div>
                <template v-if="editablePolicy">
                  <strong>作答要求 · {{ equationKinds[editablePolicy.kind] }}</strong>
                  <div v-for="field in equationOptions" :key="field.key" class="rubric-ledger__policy-heading">
                    <TCheckbox
                      class="rubric-ledger__policy-check"
                      :checked="editablePolicy[field.key] === true"
                      :data-edit-field="field.key"
                      :disabled="disabled"
                      @change="checked => editEquation(commonDetailRow!, field.key, checked)"
                    >{{ field.label }}</TCheckbox>
                    <span>{{ field.hint }}</span>
                  </div>
                </template>
                <TCheckbox v-else
                  class="rubric-ledger__policy-check"
                  data-edit-field="require_final_answer"
                  :aria-label="`${commonDetailRow.question_id} ${commonDetailRow.part_id} 要求最终答案`"
                  :checked="commonDetailRow.require_final_answer === true"
                  :disabled="disabled"
                  @change="checked => policyRequiredEdit(commonDetailRow!, checked)"
                >要求最终答案</TCheckbox>
                <label v-if="requiresProcess(commonDetailRow)">
                  <span>仅答案最高分</span>
                  <ScoreInput
                    data-edit-field="answer_only_max_score"
                    :aria-label="`${commonDetailRow.question_id} ${commonDetailRow.part_id} 仅答案最高分`"
                    :model-value="commonDetailRow.answer_only_max_score"
                    :invalid-draft="invalidScores[`${commonDetailRow.row_id}:policy`]"
                    :aria-invalid="scoreErrors[`${commonDetailRow.row_id}:policy`] ? 'true' : 'false'"
                    :disabled="disabled"
                    @update:model-value="(value, raw) => numberEdit(commonDetailRow!, value, raw, true)"
                  />
                  <small v-if="scoreErrors[`${commonDetailRow.row_id}:policy`]" class="rubric-ledger__field-error" role="alert">
                    {{ scoreErrors[`${commonDetailRow.row_id}:policy`] }}
                  </small>
                </label>
                <label v-if="!editablePolicy">
                  <span>最终答案规则</span>
                  <textarea class="app-input" rows="2"
                    data-edit-field="final_answer_rule"
                    :aria-label="`${commonDetailRow.question_id} ${commonDetailRow.part_id} 最终答案规则`"
                    :value="commonDetailRow.final_answer_rule"
                    :disabled="disabled"
                    @change="policyRuleEdit(commonDetailRow, $event)"
                  />
                </label>
              </div>
            </template>
          </div>
          <template v-else>
            <dl v-if="detailRules.length" class="rubric-detail__rules">
              <div v-for="section in detailRules" :key="section.label" :data-kind="section.kind">
                <dt>
                  <ListChecks v-if="section.kind === 'required'" :size="16" aria-hidden="true" />
                  <CircleCheck v-else-if="section.kind === 'equivalent'" :size="15" aria-hidden="true" />
                  <CircleX v-else-if="section.kind === 'excluded'" :size="15" aria-hidden="true" />
                  <span>{{ section.label }}</span>
                </dt>
                <dd>
                  <QuestionHtmlBlock v-if="section.items.length === 1" :text="rubricMath(section.items[0]!)" />
                  <ul v-else>
                    <li v-for="(item, index) in section.items" :key="index">
                      <QuestionHtmlBlock :text="rubricMath(item)" />
                    </li>
                  </ul>
                </dd>
              </div>
            </dl>
            <div v-if="!detail.row && !groupLocked(detail.group)" class="rubric-detail__policy-summary">
              <template v-if="commonDetailRow?.equation_policy">
                <strong>作答要求 · {{ equationKinds[commonDetailRow.equation_policy.kind] }}</strong>
                <p v-for="line in equationSummary" :key="line">{{ line }}</p>
              </template>
              <template v-if="requiresProcess(detail.group.reference)">
                <strong>按完成程度给整数分</strong>
                <p>完整或等价完成得满分，部分完成按有效过程或已完成的独立求值目标给分。同一错误只扣一次。</p>
                <p class="rubric-part__answer-cap">只有正确答案、无有效过程给 {{ detail.group.reference.answer_only_max_score ?? 1 }} 分。</p>
              </template>
              <template v-else>
                <strong>{{ detail.group.reference.response_mode === 'visual_construction' ? '按作图成果评分' : '各答案项分别给分' }}</strong>
                <p>不套用“仅答案 1 分”的过程题规则。</p>
              </template>
              <p>{{ detail.group.rows.every(row => row.allow_alternative_methods !== false) ? '允许其他正确解法。' : '部分评分块限定方法，同一方法的等价表达仍可得分。' }}</p>
            </div>
          </template>
        </div>
      </Transition>
    </aside>
    </div>
      </div>
    </div>
  </section>
</template>
