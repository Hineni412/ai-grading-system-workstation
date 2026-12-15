<script setup lang="ts">
import { preferredScrollBehavior, vSelectInput } from '../lib/utils'
import { formatClassName as classChoiceLabel } from '../utils/class-label'
import { Option as TOption, Checkbox as TCheckbox, Radio as TRadio } from 'tdesign-vue-next'
import TSelect from '../components/design-system/AppSelect.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, RouterLink, useRoute, useRouter } from 'vue-router'
import { Upload, FileSpreadsheet, Trash2, Pencil, CircleCheck, CircleAlert, Plus } from '@lucide/vue'
import ConfigStageRail from '../components/config/ConfigStageRail.vue'
import { useSessionStore } from '../stores/session'
import { useConfigWorkspaceStore } from '../stores/config-workspace'
import { sessionRouteDefinition } from '../navigation'
import { fetchConfigEditor } from '../api/config-workspace'
import '../styles/import-exam.css'

import { useConfirm } from '../composables/useConfirm'
import { ApiError, isAmbiguousWriteError } from '../api/errors'
import {
  confirmScoreImport,
  deleteScoreImportFile,
  type ScoreImportIssue,
  fetchScoreImportState,
  previewScoreImport,
  uploadScoreImportFile,
  type ScoreImportConfirmResult,
  type ScoreImportPlanRequest,
  type ScoreImportPreview,
  type ScoreImportSheetInfo,
  type ScoreImportState,
  type ScoreImportUploadMeta,
  type ScoreSheetMapping,
} from '../api/score-import'
import ScoreSheetMappingEditor from '../components/config/ScoreSheetMapping.vue'
import ImportAnswerCards from '../components/config/ImportAnswerCards.vue'
import StudentMatchSelect from '../components/scan-grading/StudentMatchSelect.vue'
import { fetchStudents, type StudentSummary } from '../api/students'
import AppButton from '../components/design-system/AppButton.vue'
import AppIconButton from '../components/design-system/AppIconButton.vue'
import StatusBadge from '../components/design-system/StatusBadge.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'

const route = useRoute()
const router = useRouter()
const sessionId = computed(() => Number(route.params.sessionId))
const sessionStore = useSessionStore()
const configStore = useConfigWorkspaceStore()
const currentSession = computed(() => sessionStore.sessions.find(session => session.id === sessionId.value))
const editorReady = ref(false)
const sourceReady = ref(false)
function selectConfigStage(stage: string): void {
  if (stage !== 'import') void router.push({ path: sessionRouteDefinition.path, query: { stage } })
}

const state = ref<ScoreImportState | null>(null)
const uploads = ref<ScoreImportUploadMeta[]>([])
const preview = ref<ScoreImportPreview | null>(null)
const roster = ref<StudentSummary[]>([])
const rosterStatus = ref<'loading' | 'ready' | 'error'>('loading')
const loadState = ref<'loading' | 'ready' | 'error' | 'not-import'>('loading')
const loadError = ref('')
const uploadBusy = ref(false)
const uploadMessage = ref('')
const uploadProgress = ref('')
const dragging = ref(false)
const previewLoading = ref(false)
const previewError = ref('')
const confirming = ref(false)
const confirmError = ref('')
const confirmResult = ref<ScoreImportConfirmResult | null>(null)
const receiptError = ref('')
const staleNotice = ref('')
const replaceExisting = ref(false)

const sheetClasses = ref<Record<string, Record<string, string>>>({})
const sheetMappings = ref<Record<string, Record<string, ScoreSheetMapping>>>({})
const lastCorrection = ref<{ key: string; previous?: ScoreSheetMapping }>()
function setSheetMapping(uploadId: string, name: string, value: ScoreSheetMapping) {
  if (lastCorrection.value?.key === sheetKey(uploadId, name)) lastCorrection.value = undefined
  sheetMappings.value = { ...sheetMappings.value, [uploadId]: { ...sheetMappings.value[uploadId], [name]: value } }
}
async function toggleEditor(key: string) {
  if (editingSheet.value === key) {
    editingSheet.value = ''
    await nextTick()
    focusTarget(document.getElementById(`edit-${key}`), 'nearest')
  } else {
    editingSheet.value = key
    await nextTick()
    focusTarget(document.querySelector('#import-sheet-editor input'))
  }
}
function applyCorrection(id: string, name: string, value: ScoreSheetMapping) {
  const key = sheetKey(id, name)
  const previous = sheetMappings.value[id]?.[name]
  setSheetMapping(id, name, { ...value, ignore: false })
  lastCorrection.value = { key, previous }
  void toggleEditor(key)
}
function undoCorrection(id: string, name: string) {
  const previous = lastCorrection.value?.previous
  if (previous) setSheetMapping(id, name, previous)
  else delete sheetMappings.value[id]?.[name]
  lastCorrection.value = undefined
  document.getElementById(`edit-${sheetKey(id, name)}`)?.focus()
}
const partChoices = ref<Record<string, 'parts' | 'whole'>>({})
const itemMaxInputs = ref<Record<string, string>>({})
const teacherChangesOnly = ref(false)
const teacherChanges = computed(() => preview.value?.diff?.filter(item => item.teacher_edited) ?? [])
const visibleChanges = computed(() => teacherChangesOnly.value && teacherChanges.value.length ? teacherChanges.value : preview.value?.diff)
watch(teacherChanges, rows => { if (!rows.length) teacherChangesOnly.value = false })
const studentOverrides = ref<Record<string, number | null>>({})
const includedUploadIds = ref<Set<string>>(new Set())
const fileInput = ref<HTMLInputElement | null>(null)
const showAllMapping = ref(false)
const retainedQuestionIds = ref<Set<string>>(new Set())
const activeIssueKey = ref('')
const editingSheet = ref('')
const removingId = ref('')
const filesBusy = computed(() => confirming.value || uploadBusy.value || !!removingId.value)
const { confirm: askConfirm, alert } = useConfirm()
const cards = ref<InstanceType<typeof ImportAnswerCards>>()
const sheetEditor = ref<InstanceType<typeof ScoreSheetMappingEditor>[]>([])
const ABSENT_LABELS: Record<string, string> = { absent: '缺考', unscanned: '未扫', missing_score: '成绩为空', missing_from_scores: '成绩表中未找到' }
const ROW_REASON_LABELS: Record<string, string> = { student_not_found: '名册中未找到对应学生', student_ambiguous: '存在同名学生，请选择', override_unknown: '原来选择的学生已不在名册中' }
const ISSUE_LABELS: Record<string, string> = {
  sheet_unrecognized: '工作表需要校正', sheet_scope_ambiguous: '需要选择科目或卷别',
  original_maximum_missing: '需要填写满分', missing_item_scores: '学生成绩不完整',
  duplicate_student_row: '学生成绩重复', parts_mapping_needs_confirm: '请核对小问对应',
  unknown_columns: '已忽略的辅助列', section_total_mismatch: '满分合计需要核对',
  score_above_max: '得分超过满分', missing_score_column: '缺少得分列', invalid_score: '得分无效',
  answer_key_mismatch: '答案与原卷不一致', answer_key_cell_invalid: '答案格式有误',
  total_mismatch: '逐项合计与总分不符', parent_sub_sum_mismatch: '小问合计与整题不符',
  choice_derived_total_mismatch: '选项推分与合计不符', choice_option_score_conflict: '选项与得分不符',
  parts_request_rejected: '无法按小问导入', combined_group_invalid: '合并给分需核对',
  derived_max_conflict: '推算满分有冲突', derived_max_differs: '推算满分有差异',
}
function defaultMappings(files: ScoreImportUploadMeta[]) {
  return Object.fromEntries(files.map(file => [file.upload_id, Object.fromEntries(file.sheets
    .filter(sheet => sheet.kind === 'unrecognized').map(sheet => [sheet.name, { ignore: true }]))]))
}
function sheetKey(id: string, name: string) { return `${id}:${name}` }
function displayedSheet(id: string, original: ScoreImportSheetInfo): ScoreImportSheetInfo {
  if (sheetMappings.value[id]?.[original.name]?.ignore) return original
  const parsed = preview.value?.sheets?.[id]?.find(sheet => sheet.name === original.name)
  return parsed ? { ...parsed, preview_rows: original.preview_rows } : original
}
function isSummary(sheet: ScoreImportSheetInfo) {
  return sheet.kind === 'unrecognized' && sheet.columns?.some(c => c.key === 'total' || ['总分', '得分', '成绩'].includes(c.header))
}
function sheetLabel(sheet: ScoreImportSheetInfo) { return isSummary(sheet) ? '仅总分汇总' : SHEET_KIND_LABELS[sheet.kind] }
function filenameOf(rowKey: string) { return uploads.value.find(file => rowKey.startsWith(`${file.upload_id}:`))?.filename ?? '' }
function sheetHasClass(sheet: ScoreImportSheetInfo) { return sheet.columns?.some(c => c.key === 'class' || ['班级', '班别', '行政班', '教学班'].includes(c.header)) }
const overrideRows = computed(() => Object.entries(studentOverrides.value)
  .filter(([key]) => {
    const [id, name] = key.split(':')
    return id && name && includedUploadIds.value.has(id) && !sheetMappings.value[id]?.[name]?.ignore
  }).map(([key, value]) => ({ key, value, location: key.split(':').slice(1).join(' · 第 ') })))
const absentGroups = computed(() => Object.entries(ABSENT_LABELS).map(([reason, label]) => ({
  reason, label, students: (preview.value?.students.absent ?? []).filter(s => s.reason === reason),
})).filter(group => group.students.length))
const issueTones = { block: 'error', warn: 'warning' } as const
const issueGroups = computed(() => {
  const groups = new Map<string, { key: string; title: string; level: ScoreImportIssue['level']; issues: ScoreImportIssue[]; target: string }>()
  for (const issue of [...blockIssues.value, ...warnIssues.value]) {
    const key = `${issue.level}:${issue.code}`
    const target = issueTarget(issue)
    if (!groups.has(key)) groups.set(key, { key, title: ISSUE_LABELS[issue.code] ?? (issue.column ? '题目数据需要核对' : '导入提示'), level: issue.level, issues: [], target })
    groups.get(key)!.issues.push(issue)
  }
  return [...groups.values()]
})
function issueTarget(issue: ScoreImportIssue) {
  if (['score_above_max', 'original_maximum_missing', 'section_total_mismatch', 'parts_mapping_needs_confirm',
    'parts_request_rejected', 'derived_max_conflict', 'derived_max_differs'].includes(issue.code)) return 'import-questions'
  if (issue.code === 'duplicate_student_row' && overrideRows.value.some(row => row.value === issue.student_id)) return 'import-students'
  return 'import-upload-title'
}
async function removeUpload(upload: ScoreImportUploadMeta) {
  const id = sessionId.value
  if (!await askConfirm({ title: '移除这份成绩表？', message: `将移除「${upload.filename}」及其中的 ${upload.sheets.length} 张工作表。电脑上的原文件保留，需要时可重新上传。`, confirmLabel: '移除文件', danger: true })) return
  if (id !== sessionId.value || filesBusy.value) return
  removingId.value = upload.upload_id
  uploadMessage.value = ''
  try {
    await deleteScoreImportFile(id, upload.upload_id)
    if (id !== sessionId.value) return
    uploads.value = uploads.value.filter(file => file.upload_id !== upload.upload_id)
    setIncluded(upload.upload_id, false)
    delete sheetMappings.value[upload.upload_id]
    delete sheetClasses.value[upload.upload_id]
    for (const key of Object.keys(studentOverrides.value)) if (key.startsWith(`${upload.upload_id}:`)) delete studentOverrides.value[key]
    if (lastCorrection.value?.key.startsWith(upload.upload_id + ':')) lastCorrection.value = undefined
  } catch (error) {
    if (id === sessionId.value) uploadMessage.value = error instanceof ApiError ? error.message : '文件未能移除，请重试。'
  } finally {
    if (id === sessionId.value) {
      removingId.value = ''
      await nextTick()
      focusTarget(document.getElementById('import-add-file'), 'nearest')
    }
  }
}

const SHEET_KIND_LABELS: Record<ScoreImportSheetInfo['kind'], string> = {
  scores: '小题得分明细',
  options: '客观题作答明细',
  unrecognized: '未识别',
}
const CHOICE_LABELS: Record<string, string> = {
  single: '按列导入',
  parts: '按小问导入',
  whole: '按整题导入',
  derive_options: '由作答明细推算',
  combined: '合并给分',
}

const rosterClasses = computed(() => [...new Set(
  roster.value.map((student) => student.class_name ?? '').filter(Boolean),
)].sort((left, right) => left.localeCompare(right, 'zh-CN', { numeric: true })))
const studentNameOf = computed(() => new Map(
  roster.value.map((student) => [
    student.id,
    `${student.name}（${classChoiceLabel(student.class_name)}）`,
  ]),
))
const uploadIds = computed(() => uploads.value
  .map((upload) => upload.upload_id)
  .filter((id) => includedUploadIds.value.has(id)))
const sheetNeedsClass = (sheet: ScoreImportSheetInfo) =>
  sheet.kind === 'scores' && !sheetHasClass(sheet)
const selectedSheetCount = computed(() => uploads.value.reduce((count, file) =>
  count + (includedUploadIds.value.has(file.upload_id) ? file.sheets.filter(sheet =>
    !sheetMappings.value[file.upload_id]?.[sheet.name]?.ignore).length : 0), 0))

const itemMax = computed(() => Object.fromEntries(
  Object.entries(itemMaxInputs.value)
    .filter(([, raw]) => raw.trim() !== '')
    .map(([key, raw]) => [key, Number(raw)] as const)
    .filter(([, value]) => Number.isFinite(value) && value >= 0)
))
function editMaximum(key: string, event: Event) {
  const input = event.target as HTMLInputElement
  itemMaxInputs.value[key] = input.validity.badInput ? '-' : input.value
}
function invalidMaximum(key: string) {
  const value = itemMaxInputs.value[key]
  return !!value && (!Number.isFinite(Number(value)) || Number(value) < 0)
}
const invalidItem = computed(() => mappingQuestions.value.flatMap(question => question.items)
  .find(item => invalidMaximum(item.item_id)))
function clearMaximum(key: string) {
  delete itemMaxInputs.value[key]
}
function maximumChanged(key: string) {
  const saved = state.value?.receipt?.parameters.item_max?.[key]
  const input = itemMaxInputs.value[key]
  return input !== '' && input !== (saved === undefined ? undefined : String(saved))
}
function undoMaximum(key: string) {
  const saved = state.value?.receipt?.parameters.item_max?.[key]
  if (saved === undefined) clearMaximum(key)
  else itemMaxInputs.value[key] = String(saved)
  focusTarget(document.getElementById('max-' + key), 'nearest')
}
function nextMaximum(event: KeyboardEvent) {
  if (event.isComposing) return
  const current = event.target as HTMLInputElement
  const inputs = [...(current.closest('table')?.querySelectorAll<HTMLInputElement>('.import-max__input') ?? [])]
  const next = inputs[inputs.indexOf(current) + (event.shiftKey ? -1 : 1)]
  if (next) {
    focusTarget(next, 'nearest')
    next.select()
  } else current.blur()
}

function buildRequest(): ScoreImportPlanRequest {
  return {
    upload_ids: uploadIds.value,
    sheet_classes: sheetClasses.value,
    part_choices: partChoices.value,
    item_max: itemMax.value,
    student_overrides: studentOverrides.value,
    sheet_mappings: sheetMappings.value,
  }
}

function sameValues<T>(left: Record<string, T>, right: Record<string, T>) {
  return Object.keys(left).length === Object.keys(right).length &&
    Object.entries(left).every(([key, value]) => value === right[key])
}

// Compare what reopening this exam would restore. Preview, filters and expanding a panel don't edit the plan.
const scoreDraftChanged = computed(() => {
  if (loadState.value !== 'ready') return false
  if (sheetEditor.value.some(editor => editor.dirty)) return true
  if (confirmResult.value) return false
  const receipt = state.value?.receipt
  const saved = receipt?.parameters
  if (Object.keys(itemMaxInputs.value).some(invalidMaximum)
    || !sameValues(itemMax.value, saved?.item_max ?? {})
    || !sameValues(partChoices.value, saved?.part_choices ?? {})
    || !sameValues(studentOverrides.value, saved?.student_overrides ?? {})) return true
  return uploads.value.some(file => {
    const id = file.upload_id
    if (includedUploadIds.value.has(id) !== (receipt?.upload_ids.includes(id) ?? true)) return true
    const savedSheets = saved?.sheet_mappings?.[id]
    return file.sheets.some(sheet => {
      const before = savedSheets?.[sheet.name]
      const after = sheetMappings.value[id]?.[sheet.name]
      const ignored = before?.ignore ?? (!savedSheets && sheet.kind === 'unrecognized')
      return sheetClassValue(id, sheet.name) !== (saved?.sheet_classes?.[id]?.[sheet.name] ?? '')
        || !!after?.ignore !== ignored
        || (after?.header_row ?? null) !== (before?.header_row ?? null)
        || (after?.header_rows ?? null) !== (before?.header_rows ?? null)
        || (after?.kind ?? null) !== (before?.kind ?? null)
        || !sameValues(after?.columns ?? {}, before?.columns ?? {})
        || !sameValues(after?.filters ?? {}, before?.filters ?? {})
    })
  })
})
const operationPending = computed(() => filesBusy.value || !!cards.value?.busy)
const hasDraft = computed(() => scoreDraftChanged.value || !!cards.value?.hasUnsavedWork)
let leaving = false
async function confirmLeave() {
  if (leaving) return false
  if (!operationPending.value && !hasDraft.value) return true
  leaving = true
  try {
    if (operationPending.value) {
      await alert({
        title: '请等待当前操作结束',
        message: cards.value?.busy ? '答题卡正在处理，请等处理结束或暂停后再离开。'
          : confirming.value ? '正在核对导入结果，请勿重复提交。' : '成绩表正在更新，完成后可离开。',
      })
      return false
    }
    const changes = [scoreDraftChanged.value && '成绩表、学生对应或满分设置', cards.value?.hasUnsavedWork && '答题卡调整']
      .filter(Boolean).join('和')
    const discard = await askConfirm({
      title: '放弃未保存的调整？',
      message: `${changes}尚未保存，离开会丢失这些修改。已上传的文件和已保存的成绩不受影响。`,
      confirmLabel: '放弃调整并离开', cancelLabel: '留在本页', danger: true,
    })
    return discard && !operationPending.value
  } finally { leaving = false }
}
function beforeUnload(event: BeforeUnloadEvent) {
  if (!operationPending.value && !hasDraft.value) return
  event.preventDefault()
  event.returnValue = ''
}
onBeforeRouteLeave(confirmLeave)
onBeforeRouteUpdate((to, from) => to.params.sessionId === from.params.sessionId || confirmLeave())

const blockIssues = computed(() => (preview.value?.issues ?? []).filter((issue) => issue.level === 'block'))
const warnIssues = computed(() => (preview.value?.issues ?? []).filter((issue) => issue.level === 'warn'))
const unresolvedRows = computed(() => preview.value?.students.unresolved ?? [])
const studentChoices = computed(() => new Map(unresolvedRows.value.filter(row => row.candidates.length).map((row): [string, StudentSummary[]] => {
  const candidates = new Set(row.candidates.map(candidate => candidate.student_id))
  return [row.row_key, [
    ...row.candidates.map(candidate => roster.value.find(student => student.id === candidate.student_id) ?? {
      id: candidate.student_id, name: candidate.name, class_name: candidate.class_name,
      student_code: '', created_at: null,
    }),
    ...roster.value.filter(student => !candidates.has(student.id)),
  ]]
})))
const activeIssueGroup = computed(() => issueGroups.value.find(group => group.key === activeIssueKey.value))
watch(issueGroups, groups => {
  if (!groups.some(group => group.key === activeIssueKey.value)) {
    activeIssueKey.value = groups.find(group => group.level === 'block')?.key ?? ''
  }
})

const confirmBlockedReason = computed(() => {
  if (receiptError.value) return '请先重新读取导入状态'
  if (uploadBusy.value || removingId.value) return '正在更新成绩表…'
  if (editingSheet.value) return '请先应用或取消表格校正'
  if (invalidItem.value) return `第 ${itemLabel(invalidItem.value.item_id)} 题满分应为非负数`
  if (previewLoading.value) return '正在生成预览…'
  if (!uploads.value.length) return '选择成绩表后自动预览'
  if (!uploadIds.value.length) return '请勾选本次导入的成绩表'
  if (!selectedSheetCount.value) return '请勾选要导入的工作表'
  if (previewError.value) return '预览未更新，暂不能导入'
  if (!preview.value) return '请先生成导入预览'
  if (blockIssues.value.length) return `有 ${blockIssues.value.length} 项问题需先处理`
  if (unresolvedRows.value.length > 0) return `还有 ${unresolvedRows.value.length} 行学生未对应`
  if (!preview.value.students.matched) return '没有可导入的成绩，请核对工作表和学生对应'
  if (preview.value.has_results && !replaceExisting.value) return '重新导入需确认覆盖，原卷和诊断保留'
  return ''
})
const canConfirm = computed(() => !confirming.value && confirmBlockedReason.value === '')
const sheetBadge = computed(() => {
  if (!uploads.value.length) return null
  if (!selectedSheetCount.value) return { tone: 'warning' as const, label: '未选工作表' }
  if (previewError.value) return { tone: 'danger' as const, label: '预览失败' }
  if (uploadBusy.value || previewLoading.value) return { tone: 'neutral' as const, label: '正在核对…' }
  if (issueGroups.value.some(group => group.level === 'block' && group.target === 'import-upload-title')) return { tone: 'warning' as const, label: '需核对' }
  return { tone: 'neutral' as const, label: `已选 ${selectedSheetCount.value} 张工作表` }
})
const studentsBadge = computed(() => unresolvedRows.value.length
  ? { tone: 'warning' as const, label: `${unresolvedRows.value.length} 行待对应` }
  : preview.value?.students.matched ? { tone: 'neutral' as const, label: `${preview.value.students.matched} 人有成绩` }
    : { tone: 'warning' as const, label: '无可导入成绩' })
const questionsBadge = computed(() => attentionQuestions.value.length
  ? { tone: 'warning' as const, label: `${attentionQuestions.value.length} 题需核对` }
  : { tone: 'neutral' as const, label: `共 ${mappingQuestions.value.length} 题` })
const totalVerdict = computed(() => {
  const total = preview.value?.proposed_rubric_total
  if (total === null || total === undefined) return '满分待确定'
  if (total === observedTotal.value) return '一致'
  return `相差 ${Math.abs(total - observedTotal.value)} 分`
})
const totalVerdictOk = computed(() => {
  const total = preview.value?.proposed_rubric_total
  return total !== null && total !== undefined && total === observedTotal.value
})
const barStatus = computed(() => {
  if (confirming.value) return '正在导入…'
  if (confirmResult.value && !replaceExisting.value) return `已导入 ${confirmResult.value.imported_students} 名学生的成绩`
  if (confirmBlockedReason.value) return confirmBlockedReason.value
  if (preview.value) return `${preview.value.students.matched} 人 · 满分合计 ${preview.value.proposed_rubric_total ?? '待确定'} 分 · 确认后写入教师最终分`
  return ''
})
const inProgressReason = computed(() => filesBusy.value || previewLoading.value)
const nextAction = computed(() => {
  if (inProgressReason.value || receiptError.value) return ''
  if (editingSheet.value) return '继续校正'
  if (invalidItem.value) return '修改满分'
  if (!uploads.value.length) return ''
  if (!uploadIds.value.length || !selectedSheetCount.value) return '选择工作表'
  if (previewError.value) return '重新预览'
  const group = issueGroups.value.find(g => g.level === 'block')
  if (group) return group.target === 'import-questions' ? '核对题目' : '查看问题'
  if (unresolvedRows.value.length) return rosterStatus.value === 'error' ? '重新读取学生名册' : '对应学生'
  if (preview.value && !preview.value.students.matched) return '核对成绩表'
  if (preview.value?.diff?.length) return `核对 ${preview.value.diff.length} 项变化`
  if (warnIssues.value.length) return `查看 ${warnIssues.value.length} 项提示`
  return ''
})
function focusTarget(target: HTMLElement | null, block: ScrollLogicalPosition = 'center') {
  target?.focus({ preventScroll: true })
  target?.scrollIntoView({ behavior: preferredScrollBehavior(), block })
}
function showCards() {
  focusTarget(document.getElementById('import-cards-title'), 'start')
}
function locateIssue(issue: ScoreImportIssue) {
  const target = issueTarget(issue)
  if (target === 'import-questions') {
    const input = document.getElementById('max-' + issue.column)
    focusTarget(input ?? document.getElementById('import-questions-title'))
    return
  }
  if (target === 'import-students') {
    const details = document.querySelector<HTMLDetailsElement>('.import-overrides')
    if (details) details.open = true
    focusTarget(details?.querySelector('summary') ?? document.getElementById('import-students-title'))
    return
  }
  const file = uploads.value.find(f => includedUploadIds.value.has(f.upload_id) && f.sheets.some(s => s.name === issue.sheet))
  focusTarget(file && issue.sheet ? document.getElementById('edit-' + sheetKey(file.upload_id, issue.sheet)) : document.getElementById('import-upload-title'))
}
async function goHandle() {
  if (editingSheet.value) return focusTarget(document.querySelector('#import-sheet-editor input'))
  if (invalidItem.value) return focusTarget(document.getElementById('max-' + invalidItem.value.item_id))
  if (!selectedSheetCount.value) return focusTarget(document.querySelector(uploadIds.value.length
    ? '.import-sheet-name input[type=checkbox]:not(:disabled)' : '.import-file-heading input[type=checkbox]:not(:disabled)'))
  if (previewError.value) return runPreview()
  const issue = blockIssues.value[0]
  if (issue && issueTarget(issue) === 'import-questions') return locateIssue(issue)
  if (!issue) {
    if (unresolvedRows.value.length) {
      if (rosterStatus.value === 'error') await loadRoster()
      return focusTarget(document.querySelector('.import-student-picker input:enabled')
        ?? document.getElementById(rosterStatus.value === 'error' ? 'import-roster-error' : 'import-students-title'))
    }
    if (!preview.value?.students.matched) return focusTarget(document.getElementById('import-upload-title'))
    if (preview.value.diff?.length) return focusTarget(document.getElementById('import-diff-title'))
  }
  const group = issueGroups.value[0]
  if (!group) return
  activeIssueKey.value = group.key
  await nextTick()
  focusTarget(document.getElementById('issue-trigger-' + group.key))
}
const observedTotal = computed(() => (preview.value?.questions ?? []).reduce(
  (total, question) => total + question.items.reduce(
    (sum, item) => sum + (item.observed_max ?? 0), 0,
  ), 0,
) + (preview.value?.groups ?? []).reduce((total, group) => total + (group.observed_max ?? 0), 0))

const MAX_SOURCE_TAGS: Record<string, string> = {
  sheet_rate: '均分÷得分率推算',
  sheet_parent_rate: '小问最高分合计与整题推算满分一致',
  sheet_max: '表中最高分，与原卷合计一致',
  missing: '原卷未标注，请填写',
}

function observedExceedsMax(item: { item_id: string; max_score: number | null; observed_max: number | null }): boolean {
  const maximum = itemMax.value[item.item_id] ?? item.max_score
  return maximum !== null && item.observed_max !== null && item.observed_max > maximum
}

function questionNeedsAttention(question: ScoreImportPreview['questions'][number]): boolean {
  if (question.status === 'needs_confirm') return true
  if (question.choice === 'whole' || question.choice === 'combined') return true
  return question.items.some((item) => (
    invalidMaximum(item.item_id)
    || item.max_source in MAX_SOURCE_TAGS
    || observedExceedsMax(item)
  ))
}

function sectionCheckText(check: { label: string; total: number; sum: number | null; status: string; source?: string }): string {
  if (check.source === 'sheet_rate') return `${itemLabel(check.label)} 题：整题均分÷得分率推算为 ${check.total} 分，小问合计 ${check.sum ?? '待定'} 分${check.status === 'ok' ? '，核对一致' : '，请核对'}`
  if (check.status === 'ok') return `${check.label}原卷共 ${check.total} 分，与成绩表核对一致`
  if (check.sum === null) return `${check.label}原卷共 ${check.total} 分，部分题满分未定，暂未核对`
  return `${check.label}原卷共 ${check.total} 分，成绩表合计 ${check.sum} 分，相差 ${check.total - check.sum} 分`
}

const mappingQuestions = computed(() => preview.value?.questions ?? [])
// Keep the embedded editor mounted when a score preview returns the same question list.
const cardQuestionIds = computed<string[]>(previous => {
  const ids = mappingQuestions.value.map(q => q.question_id)
  return previous && ids.length === previous.length && ids.every((id, i) => id === previous[i]) ? previous : ids
})
const attentionQuestions = computed(() => mappingQuestions.value.filter(q => q.choice !== 'combined' && questionNeedsAttention(q)))
watch(attentionQuestions, questions => {
  // Keep a question on screen after a preview resolves its warning.
  retainedQuestionIds.value = new Set([
    ...retainedQuestionIds.value,
    ...questions.map(question => question.question_id),
  ])
})
const reviewMappings = computed(() => mappingQuestions.value.filter(
  question => question.choice !== 'combined' && retainedQuestionIds.value.has(question.question_id),
))
const hasReviewMappings = computed(() => reviewMappings.value.length > 0 && mappingQuestions.value.some(
  q => q.choice !== 'combined' && !retainedQuestionIds.value.has(q.question_id),
))
const visibleQuestions = computed(() => (
  mappingQuestions.value.filter(question => question.choice !== 'combined' && (
    !hasReviewMappings.value || showAllMapping.value || retainedQuestionIds.value.has(question.question_id)
  ))
))
const orderedQuestionGroups = computed(() => {
  const combined = (preview.value?.groups ?? []).map(group => ({
    kind: 'combined' as const,
    key: `group:${group.group_id}`,
    number: Math.min(...group.question_ids.map(id => Number(questionNumber(id)))),
    group,
  }))
  const questions = visibleQuestions.value.map(question => ({
    kind: 'question' as const,
    key: `question:${question.question_id}`,
    number: Number(questionNumber(question.question_id)),
    question,
  }))
  return [...combined, ...questions].sort((a, b) => a.number - b.number)
})

function issueWhere(issue: { sheet?: string; row?: number; column?: string; message?: string }): string {
  const parts = [
    issue.sheet && !issue.message?.includes(`「${issue.sheet}」`) ? `工作表「${issue.sheet}」` : '',
    issue.row !== undefined ? `第 ${issue.row} 行` : '',
    issue.column ? `列「${issue.column}」` : '',
  ].filter(Boolean)
  return parts.length ? `${parts.join(' ')}：` : ''
}

function setIncluded(uploadId: string, checked: boolean): void {
  const next = new Set(includedUploadIds.value)
  if (checked) next.add(uploadId)
  else next.delete(uploadId)
  includedUploadIds.value = next
}

function sheetClassValue(uploadId: string, sheetName: string): string {
  return sheetClasses.value[uploadId]?.[sheetName] ?? ''
}

function setSheetClass(uploadId: string, sheetName: string, value: string): void {
  const next = { ...sheetClasses.value }
  const sheets = { ...(next[uploadId] ?? {}) }
  if (value) sheets[sheetName] = value
  else delete sheets[sheetName]
  next[uploadId] = sheets
  sheetClasses.value = next
}

function setOverride(rowKey: string, value: string): void {
  const next = { ...studentOverrides.value }
  if (value === '') delete next[rowKey]
  else next[rowKey] = value === '__skip__' ? null : Number(value)
  studentOverrides.value = next
}

function moveRange(event: KeyboardEvent) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  showAllMapping.value = event.key === 'End' || (event.key !== 'Home' && !showAllMapping.value)
  const group = event.currentTarget as HTMLElement
  void nextTick(() => group.querySelector<HTMLButtonElement>('[aria-pressed=true]')?.focus())
}

function canChooseParts(columns: string[]): boolean {
  return columns.some((column) => /[(（]\d+[)）]/.test(column))
}

function questionNumber(questionId: string): string {
  return questionId.replace(/^Q/i, '')
}

// 「Q14(P3)」→「（3）」，整题评分项显示「整题」，页面上不出现内部题号。
function partLabel(itemId: string): string {
  const part = /^Q?\d+\s*[（(]\s*P?(\d+)\s*[)）]$/i.exec(itemId)
  return part ? `（${part[1]}）` : '整题'
}

function itemLabel(itemId: string): string {
  const part = /^Q?(\d+)\s*[（(]\s*P?(\d+)\s*[)）]$/i.exec(itemId)
  return part ? `${Number(part[1])}（${Number(part[2])}）` : questionNumber(itemId)
}

function itemColumns(question: ScoreImportPreview['questions'][number], itemId: string): string {
  const columns = question.choice === 'parts'
    ? question.columns.filter(column => itemLabel(column) === itemLabel(itemId))
    : question.columns
  return columns.join('、') || (question.choice === 'derive_options' ? '作答选项' : '—')
}

function parentCheckColumns(question: ScoreImportPreview['questions'][number]): string {
  if (question.choice !== 'parts') return ''
  return question.columns.filter(column => partLabel(column) === '整题').join('、')
}

function maxSourceNotes(question: ScoreImportPreview['questions'][number]): string[] {
  const sources = new Map<string, string[]>()
  for (const item of question.items) {
    const source = MAX_SOURCE_TAGS[item.max_source] ?? (item.max_source === 'teacher' ? '手动填写' : '原卷分值')
    if (!sources.has(source)) sources.set(source, [])
    sources.get(source)!.push(partLabel(item.item_id))
  }
  return [...sources].map(([source, parts]) => (
    sources.size === 1 ? `满分依据：${source}` : `${parts.join('、')}：${source}`
  ))
}

function diffItemLabel(itemId: string): string {
  const group = preview.value?.groups.find((entry) => entry.group_id === itemId)
  return group ? `${group.label}（合并给分）` : itemLabel(itemId)
}

async function loadRoster() {
  rosterStatus.value = 'loading'
  try {
    roster.value = await fetchStudents()
    rosterStatus.value = 'ready'
  } catch { rosterStatus.value = 'error' }
}
const stageUnavailable = ref(false)
async function loadStages(id: number) {
  stageUnavailable.value = false
  try {
    const editor = await fetchConfigEditor(id)
    if (sessionId.value !== id) return
    editorReady.value = editor.configured
    sourceReady.value = editor.source !== null
  } catch {
    if (sessionId.value === id) stageUnavailable.value = true
  }
}
async function refresh(): Promise<void> {
  const id = sessionId.value
  if (!Number.isSafeInteger(id) || id <= 0) {
    loadState.value = 'not-import'
    return
  }
  loadState.value = 'loading'
  loadError.value = ''
  try {
    const next = await fetchScoreImportState(id)
    if (sessionId.value !== id) return
    if (next.kind !== 'zhixue_import') {
      loadState.value = 'not-import'
      return
    }
    state.value = next
    // The score page also opens directly; the shell hydrates editor rows only on /sessions.
    void loadStages(id)
    uploads.value = next.uploads
    sheetMappings.value = { ...defaultMappings(next.uploads), ...next.receipt?.parameters.sheet_mappings }
    const usedIds = new Set(next.receipt?.upload_ids ?? [])
    includedUploadIds.value = new Set(
      next.uploads
        .map((upload) => upload.upload_id)
        .filter((id) => next.receipt === null || usedIds.has(id)),
    )
    if (next.receipt) {
      sheetClasses.value = { ...(next.receipt.parameters.sheet_classes ?? {}) }
      partChoices.value = { ...(next.receipt.parameters.part_choices ?? {}) }
      studentOverrides.value = { ...(next.receipt.parameters.student_overrides ?? {}) }
      const maxInputs: Record<string, string> = {}
      for (const [itemId, value] of Object.entries(next.receipt.parameters.item_max ?? {})) {
        maxInputs[itemId] = String(value)
      }
      itemMaxInputs.value = maxInputs
    }
    loadState.value = 'ready'
  } catch (error) {
    if (sessionId.value !== id) return
    loadState.value = error instanceof ApiError && error.status === 404
      ? 'not-import' : 'error'
    loadError.value = error instanceof ApiError ? error.message : '请检查连接后重试。'
  }
}

async function uploadFiles(fileList: FileList | null): Promise<void> {
  dragging.value = false
  if (!fileList?.length || filesBusy.value || editingSheet.value) return
  const id = sessionId.value
  const files = Array.from(fileList)
  uploadBusy.value = true
  uploadMessage.value = ''
  const failures: string[] = []
  for (const [index, file] of files.entries()) {
    uploadProgress.value = `正在上传 ${index + 1} / ${files.length} · ${file.name}`
    try {
      const meta = await uploadScoreImportFile(id, file)
      if (sessionId.value !== id) return
      const index = uploads.value.findIndex((upload) => upload.upload_id === meta.upload_id)
      if (index >= 0) uploads.value[index] = meta
      else uploads.value.push(meta)
      sheetMappings.value = { ...defaultMappings([meta]), ...sheetMappings.value }
      includedUploadIds.value = new Set([...includedUploadIds.value, meta.upload_id])
    } catch (error) {
      if (sessionId.value !== id) return
      failures.push(error instanceof ApiError ? `${file.name}：${error.message}` : `${file.name}：上传失败`)
    }
  }
  uploadBusy.value = false
  uploadProgress.value = ''
  uploadMessage.value = failures.join('；')
}

let previewGeneration = 0
let previewTimer: ReturnType<typeof setTimeout> | undefined
async function runPreview(): Promise<void> {
  const generation = ++previewGeneration
  if (!selectedSheetCount.value) {
    preview.value = null
    previewError.value = ''
    previewLoading.value = false
    return
  }
  previewLoading.value = true
  previewError.value = ''
  try {
    const result = await previewScoreImport(sessionId.value, buildRequest())
    if (generation !== previewGeneration) return
    // Keep the keyboard on the next unresolved row only if the focused row disappears.
    const row = document.activeElement?.closest('.import-student-row')
    const index = row ? [...document.querySelectorAll('.import-student-row')].indexOf(row) : -1
    const firstPreview = !preview.value
    preview.value = result
    if (firstPreview) showAllMapping.value = !attentionQuestions.value.length
    if (row && index >= 0) {
      await nextTick()
      if (!row.isConnected && document.activeElement === document.body) {
        const inputs = document.querySelectorAll<HTMLInputElement>('.import-student-picker input')
        focusTarget(inputs[Math.min(index, inputs.length - 1)] ?? document.getElementById('import-students-title'), 'nearest')
      }
    }
  } catch (error) {
    if (generation !== previewGeneration) return
    previewError.value = error instanceof ApiError
      ? error.message
      : '预览暂时无法生成，请重试。'
  } finally {
    if (generation === previewGeneration) previewLoading.value = false
  }
}

function schedulePreview(): void {
  ++previewGeneration
  previewLoading.value = selectedSheetCount.value > 0
  previewError.value = ''
  replaceExisting.value = false
  confirmResult.value = null
  confirmError.value = ''
  staleNotice.value = ''
  if (previewTimer !== undefined) clearTimeout(previewTimer)
  if (!previewLoading.value) {
    preview.value = null
    return
  }
  previewTimer = setTimeout(() => void runPreview(), 400)
}

watch(
  [uploadIds, sheetClasses, partChoices, itemMax, studentOverrides, sheetMappings],
  schedulePreview,
  { deep: true },
)

async function readReceipt() {
  const id = sessionId.value
  confirming.value = true
  try {
    const refreshed = await fetchScoreImportState(id)
    if (sessionId.value !== id) return
    state.value = refreshed
    receiptError.value = ''
    await runPreview()
    if (!confirmResult.value) focusTarget(document.getElementById('import-upload-title'), 'start')
  } catch {
    if (sessionId.value === id && !receiptError.value) receiptError.value = '成绩已导入，回执暂时无法读取。无需重复导入。'
  } finally {
    if (sessionId.value === id) confirming.value = false
  }
}
async function confirm(): Promise<void> {
  if (!canConfirm.value || !preview.value) return
  const id = sessionId.value
  confirmResult.value = null
  confirming.value = true
  confirmError.value = ''
  staleNotice.value = ''
  try {
    const result = await confirmScoreImport(id, {
      ...buildRequest(),
      preview_revision: preview.value.preview_revision,
      replace_existing: replaceExisting.value,
    })
    if (sessionId.value !== id) return
    confirmResult.value = result
    lastCorrection.value = undefined
    replaceExisting.value = false
    await nextTick()
    focusTarget(document.getElementById('import-result-title'), 'start')
    await readReceipt()
  } catch (error) {
    if (sessionId.value !== id) return
    if (error instanceof ApiError && ['score_import_preview_stale', 'config_revision_conflict'].includes(error.code)) {
      replaceExisting.value = false
      staleNotice.value = '文件或评分结构有变化。本次未导入，请核对更新后的预览再确认。'
      await runPreview()
    } else if (isAmbiguousWriteError(error)) {
      replaceExisting.value = false
      receiptError.value = '未收到导入结果，请重新读取导入状态，核对上次导入时间和人数。'
    } else {
      confirmError.value = error instanceof ApiError
        ? error.message
        : '导入未能完成，请检查数据后重试。'
    }
  } finally {
    if (sessionId.value === id) {
      confirming.value = false
      await nextTick()
      if (confirmError.value || staleNotice.value) focusTarget(document.getElementById('import-confirm-notice'), 'nearest')
    }
  }
}

onMounted(() => {
  window.addEventListener('beforeunload', beforeUnload)
  void refresh()
  void loadRoster()
})
onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', beforeUnload)
  ++previewGeneration
  if (previewTimer !== undefined) clearTimeout(previewTimer)
})
watch(sessionId, () => {
  ++previewGeneration
  retainedQuestionIds.value = new Set()
  uploadBusy.value = false
  uploadMessage.value = uploadProgress.value = removingId.value = ''
  confirmError.value = previewError.value = ''
  confirming.value = false
  receiptError.value = ''
  lastCorrection.value = undefined
  state.value = null
  showAllMapping.value = false
  editingSheet.value = ''
  sheetMappings.value = {}
  editorReady.value = false
  sourceReady.value = false
  uploads.value = []
  preview.value = null
  confirmResult.value = null
  sheetClasses.value = {}
  partChoices.value = {}
  itemMaxInputs.value = {}
  studentOverrides.value = {}
  replaceExisting.value = false
  staleNotice.value = ''
  void refresh()
})
</script>

<template>
  <article class="import-scores import-workspace" aria-labelledby="import-scores-title">
    <PageHeader title="考试配置" title-id="import-scores-title">
      <template v-if="loadState === 'ready' && currentSession" #meta>
        <span class="page-header__text import-exam-name" :title="currentSession.name">{{ currentSession.name }}</span>
        <span v-if="currentSession.exam_date || state?.exam_date" class="import-exam-date">{{ currentSession.exam_date || state?.exam_date }}</span>
        <StatusBadge tone="neutral" label="已有成绩导入" />
        <AppIconButton label="编辑考试信息" size="small" @click="selectConfigStage('draft')">
          <Pencil :size="15" aria-hidden="true" />
        </AppIconButton>
      </template>
      <template v-if="loadState === 'ready'" #actions>
        <ConfigStageRail phase="editor" active-stage="import" :session-ready="true"
          :source-ready="sourceReady" :generation-submitted="configStore.sessionId === sessionId && configStore.jobId !== null"
          :editor-ready="editorReady" :import-session="true"
          :import-done="state?.has_results" @select="selectConfigStage" />
      </template>
    </PageHeader>

    <StatePanel v-if="loadState === 'loading'" kind="loading" title="正在读取导入状态…" />
    <StatePanel v-else-if="loadState === 'not-import'" kind="empty"
      title="这场考试无法导入成绩"
      description="请在侧栏选择已有成绩导入考试。扫描批改考试请到考试批改页上传答卷。">
      <template #actions><AppButton :as="RouterLink" to="/workbench">返回工作台</AppButton></template>
    </StatePanel>
    <StatePanel v-else-if="loadState === 'error'" kind="error"
      title="导入状态暂时无法读取" :description="loadError"
      retry-label="重新加载" @retry="refresh" />

    <template v-else>
      <div class="import-panel">
        <section v-if="confirmResult" class="import-sec" aria-labelledby="import-result-title">
          <header class="import-sec__head import-result-heading">
            <h2 id="import-result-title" tabindex="-1">导入结果</h2>
            <p role="status">已导入 {{ confirmResult.imported_students }} 名学生、{{ confirmResult.teacher_final_items }} 个评分项<template v-if="confirmResult.absent_students">，另有 {{ confirmResult.absent_students }} 人无有效成绩</template>。</p>
          </header>
          <div class="import-links">
            <AppButton :as="RouterLink" to="/results" variant="primary" size="small">去成绩中心查看</AppButton>
            <AppButton :as="RouterLink" to="/knowledge-overview" size="small">去学情总览</AppButton>
          </div>
        </section>
        <section class="import-sec import-upload-section" aria-labelledby="import-upload-title">
          <header class="import-sec__head">
            <h2 id="import-upload-title" tabindex="-1">成绩表</h2>
            <StatusBadge v-if="sheetBadge" :tone="sheetBadge.tone" :label="sheetBadge.label" />
            <FeedbackBanner v-if="stageUnavailable" tone="warning" description="暂时无法读取考试配置进度。"
              action-label="重新读取" @action="loadStages(sessionId)" />
            <FeedbackBanner v-if="rosterStatus === 'error'" id="import-roster-error" tabindex="-1" tone="error" description="学生名册读取失败，班级和学生候选暂不可用。"
              action-label="重读名册" @action="loadRoster" />
            <p v-if="uploadProgress" role="status" class="import-note">{{ uploadProgress }}</p>
            <FeedbackBanner v-if="uploadMessage" tone="error" :description="uploadMessage" dismissible @dismiss="uploadMessage = ''" />
            <div class="import-sec__side">
              <AppButton variant="ghost" size="small" @click="showCards">查看或补传答题卡</AppButton>
              <AppButton v-if="uploads.length" id="import-add-file" size="small" :disabled="filesBusy || !!editingSheet" :loading="uploadBusy" loading-label="正在上传成绩表" @click="fileInput?.click()">
                <template #leading><Plus :size="15" aria-hidden="true" /></template>添加成绩表
              </AppButton>
            </div>
          </header>
          <p v-if="state?.receipt && !confirmResult" class="import-note import-files-note">上次导入 {{ state.receipt.counts.students }} 名学生 · {{ state.receipt.imported_at.replace('T', ' ') }}。补传答题卡无需重新导入成绩。</p>
          <input
            ref="fileInput"
            type="file"
            multiple
            accept=".xlsx,.xls,.csv"
            hidden
            :disabled="filesBusy || !!editingSheet"
            aria-label="选择成绩表"
            @change="uploadFiles(($event.target as HTMLInputElement).files); ($event.target as HTMLInputElement).value = ''"
          >
          <div v-if="!uploads.length" class="import-upload-layout">
            <div class="import-upload-actions">
              <div class="import-file-picker" :class="{ 'is-dragging': dragging }" @dragover.prevent="dragging = !filesBusy"
                @dragleave.self="dragging = false" @drop.prevent="uploadFiles($event.dataTransfer?.files ?? null)">
                <Upload aria-hidden="true" />
                <div><strong>拖入题目得分表或学生选项表</strong><p>XLSX、XLS、CSV，可多选。上传后先预览，确认导入才写入成绩。</p></div>
                <AppButton id="import-add-file" variant="primary" :loading="uploadBusy" loading-label="正在上传成绩表" @click="fileInput?.click()">
                  选择成绩表
                </AppButton>
              </div>
            </div>
          </div>
          <div v-if="uploads.length" class="import-files" :class="{ 'is-dragging': dragging }"
            @dragover.prevent="dragging = !filesBusy && !editingSheet" @dragleave.self="dragging = false" @drop.prevent="uploadFiles($event.dataTransfer?.files ?? null)">
            <p class="import-note import-files-note">只选年级总表或分班明细中的一套，避免学生重复。勾选后自动预览。</p>
            <div v-for="upload in uploads" :key="upload.upload_id" class="import-file-group">
              <header class="import-file-heading">
                <TCheckbox :aria-label="`本次导入使用 ${upload.filename}`" :checked="includedUploadIds.has(upload.upload_id)" :disabled="filesBusy || !!editingSheet" @change="checked => setIncluded(upload.upload_id, checked)"><FileSpreadsheet aria-hidden="true" /><strong>{{ upload.filename }}</strong></TCheckbox>
                <span class="import-note">{{ upload.sheets.length }} 张工作表</span>
                <span v-if="state?.receipt?.upload_ids.includes(upload.upload_id)" class="import-note">已导入 · 保留备查</span>
                <AppButton v-else class="is-danger" variant="ghost" size="small" :disabled="filesBusy || !!editingSheet"
                  :loading="removingId === upload.upload_id" loading-label="正在移除上传的文件"
                  title="移除上传的文件，电脑上的原文件保留" @click="removeUpload(upload)">
                  <template #leading><Trash2 :size="15" aria-hidden="true" /></template>移除
                </AppButton>
              </header>
              <div v-for="original in upload.sheets" :key="original.name" class="import-sheet" :class="{ 'import-sheet--ignored': !includedUploadIds.has(upload.upload_id) || sheetMappings[upload.upload_id]?.[original.name]?.ignore }">
                <div v-for="sheet in [displayedSheet(upload.upload_id, original)]" :key="sheet.name" class="import-sheet-row">
                  <TCheckbox class="import-sheet-name"
                    :checked="includedUploadIds.has(upload.upload_id) && !sheetMappings[upload.upload_id]?.[sheet.name]?.ignore"
                    :disabled="!includedUploadIds.has(upload.upload_id) || filesBusy || !!editingSheet" :aria-label="`使用工作表 ${sheet.name}`"
                    @change="checked => setSheetMapping(upload.upload_id, sheet.name, { ...sheetMappings[upload.upload_id]?.[sheet.name], ignore: !checked })">
                    <span>{{ sheet.name }}<small v-if="sheetMappings[upload.upload_id]?.[sheet.name]?.ignore">已跳过</small></span>
                  </TCheckbox>
                  <span class="import-sheet-type">{{ sheetLabel(sheet) }}</span>
                  <span class="import-sheet-count">{{ sheet.row_count }} 行</span>
                  <div class="import-sheet-class">
                    <span v-if="isSummary(sheet)">不含逐题得分</span>
                    <span v-else-if="sheet.kind === 'unrecognized'">请核对表头和列名</span>
                    <span v-else-if="sheetHasClass(sheet)">按表内班级对应</span>
                    <TSelect v-select-input v-else-if="sheetNeedsClass(sheet)"
                      :disabled="!includedUploadIds.has(upload.upload_id) || !!sheetMappings[upload.upload_id]?.[sheet.name]?.ignore || filesBusy || rosterStatus !== 'ready'"
                      :aria-label="`${sheet.name} 对应班级`" :value="sheetClassValue(upload.upload_id, sheet.name)"
                      @change="setSheetClass(upload.upload_id, sheet.name, $event as string)">
                      <TOption value="" :label="sheet.class_hint ? classChoiceLabel(sheet.class_hint) + '（自动）' : '自动对应班级'" />
                      <TOption v-for="className in rosterClasses" :key="className" :value="className"
                        :label="classChoiceLabel(className)" :title="'补充班级：' + classChoiceLabel(className)" />
                    </TSelect>
                    <span v-else>按学号或姓名对应</span>
                  </div>
                  <div class="import-sheet-controls">
                    <AppButton v-if="lastCorrection?.key === sheetKey(upload.upload_id, sheet.name) && !editingSheet" variant="ghost"
                      size="small" :disabled="filesBusy" @click="undoCorrection(upload.upload_id, sheet.name)">撤销校正</AppButton>
                    <AppButton :id="'edit-' + sheetKey(upload.upload_id, sheet.name)" variant="disclosure" size="small"
                      :disabled="!includedUploadIds.has(upload.upload_id) || filesBusy || (!!editingSheet && editingSheet !== sheetKey(upload.upload_id, sheet.name))"
                      :aria-expanded="editingSheet === sheetKey(upload.upload_id, sheet.name)"
                      @click="toggleEditor(sheetKey(upload.upload_id, sheet.name))">
                      {{ editingSheet === sheetKey(upload.upload_id, sheet.name) ? '取消校正' : '校正表格' }}
                    </AppButton>
                  </div>
                </div>
                <Transition name="fx-disclosure">
                  <ScoreSheetMappingEditor v-if="editingSheet === sheetKey(upload.upload_id, original.name)" ref="sheetEditor"
                    :sheet="displayedSheet(upload.upload_id, original)" :model-value="sheetMappings[upload.upload_id]?.[original.name] ?? {}"
                    @cancel="toggleEditor(editingSheet)" @update:model-value="applyCorrection(upload.upload_id, original.name, $event)" />
                </Transition>
              </div>
            </div>
          </div>
          <StatePanel v-if="previewError" compact kind="error" title="预览未更新" :description="previewError"
            :detail="preview ? '下方保留上次预览，修改尚未核对。' : undefined" retry-label="重新预览" @retry="runPreview" />
          <StatePanel v-else-if="previewLoading && !preview" compact kind="loading" title="正在核对成绩表…" />
          <div v-if="preview && !previewError && issueGroups.length" class="import-issues" aria-label="导入检查结果">
            <div class="import-issue-triggers">
              <AppButton
                v-for="group in issueGroups" :id="`issue-trigger-${group.key}`" :key="group.key"
                variant="disclosure" size="small" class="import-issue-trigger app-notice-trigger" :data-tone="issueTones[group.level]"
                :aria-expanded="activeIssueKey === group.key" :aria-controls="`issue-details-${group.key}`"
                @click="activeIssueKey = activeIssueKey === group.key ? '' : group.key"
              ><span>{{ group.title }}</span><span class="import-issue-count">{{ group.issues.length }} 项</span></AppButton>
            </div>
            <Transition name="fx-disclosure">
              <div v-if="activeIssueGroup" :id="`issue-details-${activeIssueGroup.key}`" class="import-issue-details app-notice app-notice-detail"
                :data-tone="issueTones[activeIssueGroup.level]" role="region" :aria-labelledby="`issue-trigger-${activeIssueGroup.key}`">
                <div class="import-issue-messages"><p v-for="(issue, index) in activeIssueGroup.issues" :key="index">{{ issueWhere(issue) }}{{ issue.message }}</p></div>
                <AppButton variant="ghost" size="small" @click="locateIssue(activeIssueGroup.issues[0]!)">
                  {{ activeIssueGroup.target === 'import-students' ? '查看手动对应' : activeIssueGroup.target === 'import-upload-title' ? '核对成绩表' : '核对题目' }}
                </AppButton>
              </div>
            </Transition>
          </div>
        </section>

        <section v-if="preview" id="import-students" class="import-sec" aria-labelledby="import-students-title">
          <header class="import-sec__head">
            <h2 id="import-students-title" tabindex="-1">学生对应</h2>
            <StatusBadge v-if="!previewError" :tone="studentsBadge.tone" :label="studentsBadge.label" />
            <span v-if="unresolvedRows.length && preview.students.matched" class="import-note">{{ preview.students.matched }} 人有成绩</span>
            <span v-if="previewError" class="import-note">上次预览</span>
          </header>
            <p v-if="unresolvedRows.length" class="import-note">搜索名册中的姓名或学号完成对应；与本次考试无关的行可跳过。</p>
            <div v-if="unresolvedRows.length" class="import-student-headings" aria-hidden="true"><span>表中学生 · 需要处理</span><span>来源</span><span>对应到名册</span></div>
            <ul v-if="unresolvedRows.length" class="import-student-list" aria-label="待对应的学生">
              <li v-for="row in unresolvedRows" :key="row.row_key" class="import-student-row">
                <div class="import-student-identity">
                  <strong>{{ row.name || '姓名为空' }}</strong><span>{{ row.class ? classChoiceLabel(row.class) : '未填写班级' }}</span>
                  <p>{{ ROW_REASON_LABELS[row.reason] ?? row.reason }}</p>
                </div>
                <div class="import-student-source"><span class="import-source-name" :title="filenameOf(row.row_key)">{{ filenameOf(row.row_key) }}</span><small>{{ row.sheet }} · 第 {{ row.row }} 行</small></div>
                <div class="import-student-match">
                  <StudentMatchSelect
                    class="import-student-picker"
                    :disabled="confirming || rosterStatus !== 'ready'"
                    :model-value="studentOverrides[row.row_key] ?? undefined"
                    :students="studentChoices.get(row.row_key) ?? roster"
                    :aria-label="`${row.name || '姓名为空'} 对应学生`"
                    @update:model-value="setOverride(row.row_key, $event === undefined ? '' : String($event))"
                  />
                  <AppButton variant="ghost" size="small" :disabled="confirming" :aria-label="`跳过 ${row.name || '姓名为空'} 所在行`" @click="setOverride(row.row_key, '__skip__')">
                    {{ studentOverrides[row.row_key] === null ? '已跳过' : '跳过此行' }}
                  </AppButton>
                </div>
              </li>
            </ul>
            <div v-if="overrideRows.length || absentGroups.length" class="import-student-summaries">
              <details v-if="overrideRows.length" class="import-student-details import-overrides">
                <summary>已手动处理 {{ overrideRows.length }} 行 · 可撤销</summary>
                <div v-for="row in overrideRows" :key="row.key" class="import-override">
                  <span>{{ filenameOf(row.key) }} · {{ row.location }} 行</span>
                  <strong>{{ row.value === null ? '已跳过' : studentNameOf.get(row.value) ?? '请核对名册' }}</strong>
                  <AppButton variant="ghost" size="small" :disabled="confirming" @click="setOverride(row.key, '')">撤销</AppButton>
                </div>
              </details>
              <details v-if="absentGroups.length" class="import-student-details">
                <summary>无有效成绩 {{ preview.students.absent.length }} 人 · 查看名单</summary>
                <p class="import-note">这些学生不记为 0 分。</p>
                <div v-for="group in absentGroups" :key="group.reason" class="import-absent-group">
                  <strong>{{ group.label }} · {{ group.students.length }} 人</strong>
                  <p>{{ group.students.map(student => `${student.name}（${classChoiceLabel(student.class_name)}）`).join('、') }}</p>
                </div>
              </details>
            </div>
            <p v-if="Object.keys(preview.students.skipped_by_class).length" class="import-note">名册外班级已跳过 {{ Object.entries(preview.students.skipped_by_class).map(([name, count]) => `${classChoiceLabel(name)} ${count} 行`).join('、') }}</p>
          </section>

          <section v-if="preview" id="import-questions" class="import-sec" aria-labelledby="import-questions-title">
            <header class="import-sec__head">
              <h2 id="import-questions-title" tabindex="-1">题目与满分</h2>
              <StatusBadge v-if="!previewError" :tone="questionsBadge.tone" :label="questionsBadge.label" />
              <span v-else class="import-note">上次预览</span>
              <div class="import-sec__side">
                <span v-if="orderedQuestionGroups.length" class="import-note">满分框按 Enter 移到下一项</span>
                <div v-if="hasReviewMappings" class="app-segmented" role="group" aria-label="题目显示范围" @keydown="moveRange">
                  <button type="button" :tabindex="showAllMapping ? -1 : 0" :aria-pressed="!showAllMapping" @click="showAllMapping = false">本轮核对 {{ reviewMappings.length }}</button>
                  <button type="button" :tabindex="showAllMapping ? 0 : -1" :aria-pressed="showAllMapping" @click="showAllMapping = true">全部 {{ mappingQuestions.length }}</button>
                </div>
              </div>
            </header>
            <div class="import-table-wrap"><table class="app-table import-map-table" aria-label="题目与满分对应表">
              <colgroup><col style="width: 88px"><col style="width: 90px"><col style="width: 140px"><col style="width: 192px"><col style="width: 108px"><col style="width: 124px"><col></colgroup>
              <thead><tr><th scope="col">题号</th><th scope="col">评分项</th><th scope="col">成绩表列</th><th scope="col">导入方式</th><th scope="col" class="is-num">满分（分）</th><th scope="col" class="is-num">表中最高（分）</th><th scope="col">满分依据</th></tr></thead>
              <tbody>
                <template v-for="entry in orderedQuestionGroups" :key="entry.key">
                  <tr v-if="entry.kind === 'combined'">
                    <th scope="row">{{ entry.group.label }}</th>
                    <td>合并给分</td>
                    <td>包含 {{ entry.group.question_ids.map(questionNumber).join('、') }} 题</td>
                    <td>合并给分</td>
                    <td class="is-num">{{ entry.group.max_score ?? '待确定' }}</td>
                    <td class="is-num">{{ entry.group.observed_max ?? '—' }}</td>
                    <td class="import-basis">满分 {{ entry.group.counts.full }} 人 · 0 分 {{ entry.group.counts.zero }} 人 · 中间分 {{ entry.group.counts.intermediate + entry.group.counts.derived }} 人；满分和 0 分计入掌握度，中间分只计入总分和排名</td>
                  </tr>
                  <template v-else>
                    <tr v-for="(item, itemIndex) in entry.question.items" :key="item.item_id"
                      :class="{ 'is-attention': questionNeedsAttention(entry.question) }">
                      <th v-if="itemIndex === 0" scope="row" :rowspan="entry.question.items.length">第 {{ questionNumber(entry.question.question_id) }} 题</th>
                      <td>{{ partLabel(item.item_id).replace(/^（(.+)）$/, '小问$1') }}</td>
                      <td>{{ itemColumns(entry.question, item.item_id) }}</td>
                      <td v-if="itemIndex === 0" :rowspan="entry.question.items.length">
                        <div v-if="entry.question.choice === 'parts' || (entry.question.choice === 'whole' && canChooseParts(entry.question.columns))" class="import-question-choices" role="group" :aria-label="`第 ${questionNumber(entry.question.question_id)} 题导入方式`">
                          <TRadio class="import-radio" :disabled="confirming" :name="`part-${entry.question.question_id}`" :checked="entry.question.choice === 'parts'" @change="partChoices[entry.question.question_id] = 'parts'">按小问</TRadio>
                          <TRadio class="import-radio" :disabled="confirming" :name="`part-${entry.question.question_id}`" :checked="entry.question.choice === 'whole'" @change="partChoices[entry.question.question_id] = 'whole'">按整题</TRadio>
                        </div>
                        <span v-else class="import-note">{{ CHOICE_LABELS[entry.question.choice] ?? entry.question.choice }}</span>
                      </td>
                      <td class="is-num">
                        <input
                          class="app-input import-max__input" type="number" min="0" step="0.5"
                          :id="'max-' + item.item_id" :disabled="confirming"
                          :aria-invalid="invalidMaximum(item.item_id) || observedExceedsMax(item)"
                          :aria-describedby="invalidMaximum(item.item_id) || observedExceedsMax(item) ? 'max-error-' + item.item_id : undefined"
                          :aria-label="`第 ${questionNumber(entry.question.question_id)} 题${partLabel(item.item_id) === '整题' ? '' : partLabel(item.item_id)} 满分`"
                          :value="itemMaxInputs[item.item_id] ?? (item.max_score !== null ? String(item.max_score) : '')"
                          :placeholder="itemMaxInputs[item.item_id] === undefined && item.suggested_max !== null ? `最高 ${item.suggested_max}` : ''"
                          @input="editMaximum(item.item_id, $event)" @keydown.enter.prevent="nextMaximum"
                          @blur="itemMaxInputs[item.item_id] === '' && clearMaximum(item.item_id)"
                        >
                        <p v-if="invalidMaximum(item.item_id) || observedExceedsMax(item)" :id="'max-error-' + item.item_id" class="import-max-error">
                          {{ invalidMaximum(item.item_id) ? '请填非负数' : '低于最高分' }}
                        </p>
                      </td>
                      <td class="is-num" :class="{ 'import-observed--over': observedExceedsMax(item) }">{{ item.observed_max ?? '—' }}</td>
                      <td v-if="itemIndex === 0" :rowspan="entry.question.items.length" class="import-basis">
                        <p v-for="note in maxSourceNotes(entry.question)" :key="note">{{ note.replace(/^满分依据：/, '') }}</p>
                        <p v-if="parentCheckColumns(entry.question)">整题列 {{ parentCheckColumns(entry.question) }} 仅用于核对小问合计。</p>
                        <p v-if="entry.question.status === 'needs_confirm'" class="import-question-attention">请核对原卷与成绩表的小问顺序。
                          <AppButton variant="ghost" size="small" :disabled="confirming" @click="partChoices[entry.question.question_id] = 'parts'">确认按小问</AppButton>
                        </p>
                        <template v-for="part in entry.question.items" :key="part.item_id">
                          <AppButton v-if="maximumChanged(part.item_id)"
                            variant="ghost" size="small" :disabled="confirming" @click="undoMaximum(part.item_id)">
                            撤销{{ partLabel(part.item_id) === '整题' ? '' : partLabel(part.item_id) }}手填满分
                          </AppButton>
                        </template>
                      </td>
                    </tr>
                  </template>
                </template>
                <tr v-if="!orderedQuestionGroups.length"><td colspan="7"><StatePanel compact kind="empty" title="没有可对应的题目" description="请核对成绩表的得分列和表头。" /></td></tr>
              </tbody>
              <tfoot>
                <tr>
                  <th scope="row" colspan="4">全卷合计（按评分项相加）</th>
                  <td class="is-num">{{ preview.proposed_rubric_total ?? '待确定' }}</td>
                  <td class="is-num">{{ observedTotal }}</td>
                  <td :class="{ 'is-success': totalVerdictOk }"><span class="import-verdict"><CircleCheck v-if="totalVerdictOk" :size="15" aria-hidden="true" class="import-verdict-icon" />{{ totalVerdict }}</span></td>
                </tr>
              </tfoot>
            </table></div>
            <div v-if="preview.section_checks.length" class="import-section-checks">
              <p v-for="check in preview.section_checks" :key="check.label" class="import-note">{{ sectionCheckText(check) }}</p>
            </div>
          </section>

        <section v-if="preview?.diff?.length" class="import-sec" aria-labelledby="import-diff-title">
          <header class="import-sec__head">
            <h2 id="import-diff-title" tabindex="-1">重新导入的变化</h2>
            <StatusBadge :tone="teacherChanges.length ? 'warning' : 'neutral'" :label="`${preview.diff.length} 项`" />
            <TCheckbox v-if="teacherChanges.length" v-model="teacherChangesOnly">只看教师改过的 {{ teacherChanges.length }} 项</TCheckbox>
          </header>
          <p class="import-note import-files-note">下表列出新增和分数变化的项目。确认覆盖会替换上次导入的全部成绩，包括教师改过的分数。</p>
          <div class="import-table-wrap"><table class="app-table" aria-label="重新导入的分数变化">
            <thead>
              <tr><th scope="col">学生</th><th scope="col">评分项</th><th class="is-num" scope="col">原分</th><th class="is-num" scope="col">新分</th><th scope="col">说明</th></tr>
            </thead>
            <tbody>
              <tr v-for="entry in visibleChanges" :key="`${entry.student_id}:${entry.item_id}`">
                <th scope="row">{{ studentNameOf.get(entry.student_id) ?? `学生 ${entry.student_id}` }}</th>
                <td>{{ diffItemLabel(entry.item_id) }}</td>
                <td class="is-num">{{ entry.old_score ?? '—' }}</td>
                <td class="is-num">{{ entry.new_score }}</td>
                <td><StatusBadge v-if="entry.teacher_edited" tone="warning" label="导入后教师改过" /><span v-else-if="entry.old_score === null">新增</span></td>
              </tr>
            </tbody>
          </table></div>
        </section>

        <section class="import-sec" aria-labelledby="import-cards-title">
          <header class="import-sec__head">
            <h2 id="import-cards-title" tabindex="-1">答题卡（可选）</h2>
          </header>
          <ImportAnswerCards ref="cards" :key="sessionId" :session-id="sessionId" :question-ids="cardQuestionIds"
            :roster="roster" :roster-status="rosterStatus" @retry-roster="loadRoster" />
        </section>

        <footer class="import-sticky-bar">
          <div v-if="staleNotice || confirmError || receiptError" id="import-confirm-notice" tabindex="-1">
            <FeedbackBanner v-if="receiptError" tone="warning" :description="receiptError"
              :action-label="confirming ? undefined : '重新读取导入状态'" @action="readReceipt" />
            <FeedbackBanner v-else-if="staleNotice" tone="warning" :description="staleNotice" dismissible @dismiss="staleNotice = ''" />
            <FeedbackBanner v-else tone="error" :description="confirmError" dismissible @dismiss="confirmError = ''" />
          </div>
          <div class="import-sticky-bar__status" :class="{ 'is-warning': !inProgressReason && !!confirmBlockedReason, 'is-success': !!confirmResult }">
            <CircleCheck v-if="confirmResult && !replaceExisting" aria-hidden="true" />
            <CircleAlert v-else-if="!inProgressReason && confirmBlockedReason && uploads.length" aria-hidden="true" />
            <span role="status">{{ barStatus }}</span>
            <AppButton v-if="nextAction" variant="ghost" size="small" @click="goHandle">{{ nextAction }}</AppButton>
          </div>
          <div class="import-sticky-bar__actions">
            <AppButton variant="ghost" :disabled="confirming" @click="selectConfigStage('source')">返回题目资料</AppButton>
            <TCheckbox v-if="preview?.has_results" id="import-overwrite" class="import-radio import-replace" v-model="replaceExisting"
              :disabled="inProgressReason || !!previewError || !!editingSheet || !!receiptError">
              覆盖本场上次导入的全部成绩<template v-if="state?.receipt">（{{ state.receipt.counts.students }} 名学生）</template>
            </TCheckbox>
            <AppButton variant="primary" :disabled="!canConfirm" :loading="confirming" loading-label="正在导入成绩" @click="confirm">
              确认导入
            </AppButton>
          </div>
        </footer>
      </div>
    </template>
  </article>
</template>

<style scoped>
.import-scores { padding-bottom: var(--space-8); }
.import-upload-section { container: import-upload / inline-size; }
.import-panel:has(.import-card-editor) .import-sticky-bar { position: static; }
.import-upload-layout { display: grid; gap: var(--space-4) var(--space-6); align-items: start; }
.import-upload-actions, .import-files { min-width: 0; }
.import-files { container: import-files / inline-size; }
.import-sec .import-file-picker { margin: 0; }
.import-table-wrap { width: 100%; max-height: 55vh; overflow: auto; scroll-padding-block: var(--space-9); }
.import-sec .app-table { width: 100%; min-width: 640px; border-collapse: separate; border-spacing: 0; }
.import-sec .import-map-table { min-width: 950px; table-layout: fixed; }
.import-table-wrap thead th { position: sticky; inset-block-start: 0; z-index: 2; }
.import-table-wrap tfoot :is(th, td) { position: sticky; inset-block-end: 0; background: var(--color-bg-subtle); z-index: 1; }
.import-sec .app-table :is(th, td) { overflow-wrap: anywhere; }
.import-note { color: var(--color-text-secondary); font-size: var(--font-size-caption); margin: 0; overflow-wrap: anywhere; }
.import-radio { display: inline-flex; align-items: center; gap: 4px; margin-right: var(--space-3); white-space: nowrap; }
.import-replace { display: flex; align-items: flex-start; white-space: normal; }
.import-max__input { --app-control-height: var(--control-height-small); width: 4.25rem; max-width: 100%; min-height: var(--control-height-small); text-align: end; }
.import-observed--over { color: var(--color-danger); font-weight: var(--font-weight-semibold); }
.import-max-error { margin: var(--space-1) 0 0; color: var(--color-danger); font-size: var(--font-size-caption); }
.import-max__input[aria-invalid=true] { border-color: var(--color-danger); }
.import-result-heading { flex-wrap: wrap; }
.import-result-heading > p { margin: 0; color: var(--color-success); }
.import-links { display: flex; flex-wrap: wrap; gap: var(--space-4); }
.import-sec .is-dragging { background: var(--color-accent-subtle); outline: var(--border-width) dashed var(--color-accent); }
.import-sec > :is(.feedback-banner, .state-panel) { margin-block: var(--space-2); }
.import-panel :is(h2, summary, button, input) { scroll-margin-block: 7rem 5rem; }
.import-table-wrap input { scroll-margin-block: var(--space-1); }
.import-files-note { margin: 0 0 var(--space-3); }
.import-file-group { border-block-start: 1px solid var(--color-border-default); }
.import-file-heading { display: flex; align-items: center; gap: var(--space-3); padding-block: var(--space-3); }
.import-file-heading :deep(.t-checkbox__label) { display: inline-flex; align-items: center; gap: var(--space-3); min-width: 0; white-space: normal; }
.import-file-heading label { display: flex; align-items: flex-start; gap: var(--space-3); flex: 1; min-width: 0; }
.import-file-heading :deep(.t-checkbox__input), .import-sheet-name :deep(.t-checkbox__input) { margin-block-start: var(--space-1); }
.import-file-heading strong { overflow-wrap: anywhere; font-size: var(--font-size-dense); font-weight: var(--font-weight-medium); }
.import-file-heading svg { flex: none; width: 18px; height: 18px; color: var(--color-text-secondary); }
.import-file-heading .app-button, .import-file-heading > span { flex: none; }
.import-sheet-row { display: grid; grid-template-columns: minmax(0, 1.3fr) 9rem 5rem minmax(0, 1fr) 12rem; align-items: center; gap: var(--space-4); padding: var(--space-2) var(--space-3); margin-inline-start: var(--space-5); border-block-start: var(--border-width) solid var(--color-border-subtle); font-size: var(--font-size-dense); }
.import-sheet-controls { display: flex; gap: var(--space-1); justify-content: end; flex-wrap: wrap; }
.import-sheet-name { display: flex; gap: var(--space-3); align-items: flex-start; min-width: 0; }
.import-sheet-name :deep(.t-checkbox__label) { overflow-wrap: anywhere; min-width: 0; white-space: normal; }
.import-sheet-name small { color: var(--color-text-secondary); font-size: var(--font-size-caption); margin-inline-start: var(--space-2); }
.import-sheet-count { font-variant-numeric: tabular-nums; color: var(--color-text-secondary); text-align: end; }
.import-sheet-class, .import-sheet-type { color: var(--color-text-secondary); font-size: var(--font-size-caption); white-space: nowrap; }
.import-sheet-class .app-select { --app-control-height: var(--control-height-small); max-width: 100%; width: 14rem; }
.import-sheet--ignored .import-sheet-row { background: var(--color-bg-subtle); }
.import-issues { margin-block: var(--space-3) var(--space-2); }
.import-issue-triggers { display: flex; flex-wrap: wrap; gap: var(--space-2) var(--space-3); }
.import-issue-trigger :deep(.app-button__label) { gap: var(--space-2); }
.import-issue-count { font-variant-numeric: tabular-nums; font-weight: var(--font-weight-regular); }
.import-issue-details { margin-top: var(--space-2); padding: var(--space-3); border-radius: var(--radius-control); font-size: var(--font-size-caption); }
.import-issue-messages { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 24rem), 1fr)); gap: var(--space-2) var(--space-6); max-height: 18rem; overflow: auto; }
.import-issue-messages:has(> :only-child) { grid-template-columns: minmax(0, 1fr); }
.import-issue-messages p { margin: 0; line-height: var(--line-height-body); overflow-wrap: anywhere; }
.import-issue-details .app-button { margin-block-start: var(--space-1); }
.import-verdict-icon { color: var(--color-success); }
.import-verdict { display: inline-flex; align-items: center; gap: var(--space-1); white-space: nowrap; }
.import-student-list { list-style: none; padding: 0; margin: 0; }
.import-student-headings, .import-student-row { display: grid; grid-template-columns: minmax(10rem, .9fr) minmax(10rem, 1fr) minmax(19rem, 1.3fr); gap: var(--space-5); align-items: center; }
.import-student-headings { margin-top: var(--space-3); padding-block: var(--space-2); border-bottom: var(--border-width) solid var(--color-border-strong); color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.import-student-row { padding-block: var(--space-3); }
.import-student-row + .import-student-row { border-top: var(--border-width) solid var(--color-border-subtle); }
.import-sec[id="import-students"], .import-sec[id="import-questions"] { scroll-margin-top: 8rem; }
.import-student-identity { display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--space-1) var(--space-2); font-size: var(--font-size-dense); }
.import-student-identity > span, .import-student-identity p, .import-student-source { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.import-student-identity p { flex-basis: 100%; margin: 0; }
.import-student-source { min-width: 0; }
.import-student-source small { font-size: inherit; }
.import-source-name { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.import-student-match { display: flex; align-items: center; gap: var(--space-2); min-width: 0; }
.import-student-picker { min-width: 0; flex: 1; }
.import-student-summaries { display: flex; flex-wrap: wrap; gap: var(--space-4) var(--space-8); align-items: flex-start; }
.import-student-details { font-size: var(--font-size-dense); min-width: 0; max-width: 100%; overflow-wrap: anywhere; }
.import-student-details[open] { flex-basis: 100%; }
.import-student-details summary { padding-block: var(--space-2); cursor: pointer; }
.import-absent-group { display: grid; grid-template-columns: auto 1fr; gap: var(--space-3); padding-block: var(--space-2); font-size: var(--font-size-caption); }
.import-absent-group p { margin: 0; color: var(--color-text-secondary); line-height: var(--line-height-body); }
.import-section-checks { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 24rem), 1fr)); gap: var(--space-2) var(--space-6); margin-top: var(--space-3); }
.import-section-checks .import-note { margin: 0; }
.import-override { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); font-size: var(--font-size-caption); }
.import-override > span { flex: 1; overflow-wrap: anywhere; }
.import-question-choices { display: flex; gap: var(--space-3); font-size: var(--font-size-caption); }
.import-question-choices .import-radio { margin: 0; }
.import-question-attention { color: var(--color-warning); }
@container import-files (max-width: 50rem) {
  .import-sheet-row { grid-template-columns: minmax(8rem, 1fr) 8rem 4rem auto; gap: var(--space-2); }
  .import-sheet-class { grid-column: 1 / 4; grid-row: 2; }
  .import-sheet-controls { grid-column: 4; grid-row: 1 / 3; }
}
@container import-files (max-width: 34rem) {
  .import-file-heading { flex-wrap: wrap; }
  .import-file-heading label { flex-basis: calc(100% - 5rem); }
  .import-file-heading > span { display: none; }
  .import-sheet-row { margin-inline-start: 0; grid-template-columns: minmax(6rem, 1fr) 5rem auto; }
  .import-sheet-type { grid-column: 1; grid-row: 2; }
  .import-sheet-class { grid-column: 1 / 3; grid-row: 3; }
  .import-sheet-count { grid-column: 2; grid-row: 1; }
  .import-sheet-controls { grid-column: 3; grid-row: 1 / 4; }
}
@media (max-width: 1100px) {
  .import-student-headings { display: none; }
  .import-student-row { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: var(--space-2) var(--space-4); }
  .import-student-match { grid-column: 1 / -1; max-width: 32rem; }
}
@media (max-width: 720px) {
  .import-sec { padding: var(--space-4); }
  .import-student-row { grid-template-columns: minmax(0, 1fr); }
  .import-student-match { max-width: none; }
  .import-absent-group { grid-template-columns: 1fr; gap: var(--space-1); }
}
</style>
