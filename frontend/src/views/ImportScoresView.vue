<script setup lang="ts">
import { vSelectInput } from '../lib/utils'
import { Option as TOption, Checkbox as TCheckbox, Radio as TRadio } from 'tdesign-vue-next'
import TSelect from '../components/design-system/AppSelect.vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Upload, FileSpreadsheet, Trash2, ChevronRight } from '@lucide/vue'
import ConfigStageRail from '../components/config/ConfigStageRail.vue'
import { useSessionStore } from '../stores/session'
import { useConfigWorkspaceStore } from '../stores/config-workspace'
import { sessionRouteDefinition } from '../navigation'
import { fetchConfigEditor } from '../api/config-workspace'
import '../styles/import-exam.css'

import { useConfirm } from '../composables/useConfirm'
import { ApiError } from '../api/errors'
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
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'

const route = useRoute()
const sessionId = computed(() => Number(route.params.sessionId))
const sessionStore = useSessionStore()
const configStore = useConfigWorkspaceStore()
const currentSession = computed(() => sessionStore.sessions.find(session => session.id === sessionId.value))
const editorReady = ref(false)
const sourceReady = ref(false)
function selectConfigStage(stage: string): void {
  if (stage !== 'import') window.location.assign(`${sessionRouteDefinition.path}?stage=${stage}`)
}

const state = ref<ScoreImportState | null>(null)
const uploads = ref<ScoreImportUploadMeta[]>([])
const preview = ref<ScoreImportPreview | null>(null)
const roster = ref<StudentSummary[]>([])
const loadState = ref<'loading' | 'ready' | 'error' | 'not-import'>('loading')
const loadError = ref('')
const uploadBusy = ref(false)
const uploadMessage = ref('')
const previewLoading = ref(false)
const previewError = ref('')
const confirming = ref(false)
const confirmError = ref('')
const confirmResult = ref<ScoreImportConfirmResult | null>(null)
const staleNotice = ref('')
const replaceExisting = ref(false)

const sheetClasses = ref<Record<string, Record<string, string>>>({})
const sheetMappings = ref<Record<string, Record<string, ScoreSheetMapping>>>({})
function setSheetMapping(uploadId: string, name: string, value: ScoreSheetMapping) {
  sheetMappings.value = { ...sheetMappings.value, [uploadId]: { ...sheetMappings.value[uploadId], [name]: value } }
}
const partChoices = ref<Record<string, 'parts' | 'whole'>>({})
const itemMaxInputs = ref<Record<string, string>>({})
const studentOverrides = ref<Record<string, number | null>>({})
const includedUploadIds = ref<Set<string>>(new Set())
const fileInput = ref<HTMLInputElement | null>(null)
const showAllMapping = ref(false)
const retainedQuestionIds = ref<Set<string>>(new Set())
const activeIssueKey = ref('')
const editingSheet = ref('')
const removingId = ref('')
const { confirm: askConfirm } = useConfirm()
const ABSENT_LABELS: Record<string, string> = { absent: '缺考', unscanned: '未扫', missing_score: '成绩为空', missing_from_scores: '成绩表中未找到' }
const ROW_REASON_LABELS: Record<string, string> = { student_not_found: '名册中未找到对应学生', student_ambiguous: '存在同名学生，请选择', override_unknown: '原来选择的学生已不在名册中' }
const ISSUE_LABELS: Record<string, string> = {
  sheet_unrecognized: '工作表需要校正', sheet_scope_ambiguous: '需要选择科目或卷别',
  original_maximum_missing: '需要填写满分', missing_item_scores: '学生成绩不完整',
  duplicate_student_row: '学生成绩重复', parts_mapping_needs_confirm: '请核对小问对应',
  unknown_columns: '已忽略的辅助列', section_total_mismatch: '满分合计需要核对',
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
const overrideRows = computed(() => Object.entries(studentOverrides.value).map(([key, value]) => ({ key, value, location: key.split(':').slice(1).join(' · 第 ') })))
const absentGroups = computed(() => Object.entries(ABSENT_LABELS).map(([reason, label]) => ({
  reason, label, students: (preview.value?.students.absent ?? []).filter(s => s.reason === reason),
})).filter(group => group.students.length))
const issueGroups = computed(() => {
  const groups = new Map<string, { key: string; title: string; level: string; issues: ScoreImportIssue[]; target: string }>()
  for (const issue of [...blockIssues.value, ...warnIssues.value]) {
    const key = `${issue.level}:${issue.code}`
    const target = issue.student_id ? 'import-students' : issue.sheet ? 'import-upload-title' : 'import-questions'
    if (!groups.has(key)) groups.set(key, { key, title: ISSUE_LABELS[issue.code] ?? (issue.column ? '题目数据需要核对' : '导入提示'), level: issue.level, issues: [], target })
    groups.get(key)!.issues.push(issue)
  }
  return [...groups.values()]
})
async function removeUpload(upload: ScoreImportUploadMeta) {
  if (!await askConfirm({ title: '移除这份成绩表？', message: `将移除「${upload.filename}」及其中的 ${upload.sheets.length} 张工作表。电脑上的原文件保留，需要时可重新上传。`, confirmLabel: '移除文件', danger: true })) return
  removingId.value = upload.upload_id
  uploadMessage.value = ''
  try {
    await deleteScoreImportFile(sessionId.value, upload.upload_id)
    uploads.value = uploads.value.filter(file => file.upload_id !== upload.upload_id)
    setIncluded(upload.upload_id, false)
    delete sheetMappings.value[upload.upload_id]
    delete sheetClasses.value[upload.upload_id]
    for (const key of Object.keys(studentOverrides.value)) if (key.startsWith(`${upload.upload_id}:`)) delete studentOverrides.value[key]
    editingSheet.value = ''
  } catch (error) { uploadMessage.value = error instanceof ApiError ? error.message : '文件未能移除，请重试。' }
  finally { removingId.value = '' }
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
    `${student.name}${student.class_name ? `（${student.class_name}班）` : ''}`,
  ]),
))
const uploadIds = computed(() => uploads.value
  .map((upload) => upload.upload_id)
  .filter((id) => includedUploadIds.value.has(id)))
const sheetNeedsClass = (sheet: ScoreImportSheetInfo) =>
  sheet.kind === 'scores' && !sheetHasClass(sheet)

const itemMax = computed(() => Object.fromEntries(
  Object.entries(itemMaxInputs.value)
    .filter(([, raw]) => raw.trim() !== '')
    .map(([key, raw]) => [key, Number(raw)] as const)
    .filter(([, value]) => Number.isFinite(value) && value >= 0)
))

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

const blockIssues = computed(() => (preview.value?.issues ?? []).filter((issue) => issue.level === 'block'))
const warnIssues = computed(() => (preview.value?.issues ?? []).filter((issue) => issue.level === 'warn'))
const unresolvedRows = computed(() => preview.value?.students.unresolved ?? [])
const studentChoices = computed(() => new Map(unresolvedRows.value.map((row): [string, StudentSummary[]] => {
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
  if (uploadBusy.value || removingId.value) return '正在更新成绩表…'
  if (editingSheet.value) return '请先应用或取消表格校正'
  if (previewLoading.value) return '正在生成预览…'
  if (!uploadIds.value.length) return '请至少选择一份成绩表'
  if (!preview.value) return '请先生成导入预览'
  if (blockIssues.value.length > 0) return `还有 ${blockIssues.value.length} 个阻断问题`
  if (unresolvedRows.value.length > 0) return `还有 ${unresolvedRows.value.length} 行学生未对应`
  if (preview.value.has_results && !replaceExisting.value) return '请勾选「覆盖已有成绩」'
  return ''
})
const canConfirm = computed(() => !confirming.value && confirmBlockedReason.value === '')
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
    itemMaxInputs.value[item.item_id] !== undefined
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
const attentionQuestions = computed(() => mappingQuestions.value.filter(q => q.choice !== 'combined' && questionNeedsAttention(q)))
watch(attentionQuestions, questions => {
  // Keep a question on screen after a preview resolves its warning.
  retainedQuestionIds.value = new Set([
    ...retainedQuestionIds.value,
    ...questions.map(question => question.question_id),
  ])
})
const visibleQuestions = computed(() => (
  mappingQuestions.value.filter(question => question.choice !== 'combined' && (
    showAllMapping.value || retainedQuestionIds.value.has(question.question_id)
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

function classChoiceLabel(name: string): string {
  return name.endsWith('班') ? name : name + ' 班'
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

async function refresh(): Promise<void> {
  const id = sessionId.value
  if (!Number.isSafeInteger(id) || id <= 0) return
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
    void fetchConfigEditor(id).then(editor => {
      if (sessionId.value !== id) return
      editorReady.value = editor.configured
      sourceReady.value = editor.source !== null
    }).catch(() => { /* keep stages unavailable until their readiness is known */ })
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
    loadError.value = '导入状态暂时无法读取，请重试。'
  }
}

async function uploadFiles(fileList: FileList | null): Promise<void> {
  if (!fileList || uploadBusy.value) return
  const id = sessionId.value
  uploadBusy.value = true
  uploadMessage.value = ''
  const failures: string[] = []
  for (const file of Array.from(fileList)) {
    try {
      const meta = await uploadScoreImportFile(id, file)
      if (sessionId.value !== id) return
      const index = uploads.value.findIndex((upload) => upload.upload_id === meta.upload_id)
      if (index >= 0) uploads.value[index] = meta
      else uploads.value.push(meta)
      sheetMappings.value = { ...defaultMappings([meta]), ...sheetMappings.value }
      includedUploadIds.value = new Set([...includedUploadIds.value, meta.upload_id])
    } catch (error) {
      failures.push(error instanceof ApiError ? `${file.name}：${error.message}` : `${file.name}：上传失败`)
    }
  }
  uploadBusy.value = false
  uploadMessage.value = failures.join('；')
}

let previewGeneration = 0
let previewTimer: ReturnType<typeof setTimeout> | undefined
async function runPreview(): Promise<void> {
  const generation = ++previewGeneration
  if (uploadIds.value.length === 0) {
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
    preview.value = result
  } catch (error) {
    if (generation !== previewGeneration) return
    preview.value = null
    previewError.value = error instanceof ApiError
      ? error.message
      : '预览暂时无法生成，请重试。'
  } finally {
    if (generation === previewGeneration) previewLoading.value = false
  }
}

function schedulePreview(): void {
  ++previewGeneration
  previewLoading.value = uploadIds.value.length > 0
  confirmResult.value = null
  if (previewTimer !== undefined) clearTimeout(previewTimer)
  previewTimer = setTimeout(() => void runPreview(), 400)
}

watch(
  [uploadIds, sheetClasses, partChoices, itemMax, studentOverrides, sheetMappings],
  schedulePreview,
  { deep: true },
)

async function confirm(): Promise<void> {
  if (!canConfirm.value || !preview.value) return
  const id = sessionId.value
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
    replaceExisting.value = false
    const refreshed = await fetchScoreImportState(id)
    if (sessionId.value !== id) return
    state.value = refreshed
    await runPreview()
  } catch (error) {
    if (sessionId.value !== id) return
    if (error instanceof ApiError && error.code === 'score_import_preview_stale') {
      staleNotice.value = '文件或评分结构有变化，预览已刷新，请重新核对后再确认。'
      await runPreview()
    } else {
      confirmError.value = error instanceof ApiError
        ? error.message
        : '导入未能完成，请检查数据后重试。'
    }
  } finally {
    confirming.value = false
  }
}

onMounted(() => {
  void refresh()
  void fetchStudents().then((students) => { roster.value = students }).catch(() => {})
})
onBeforeUnmount(() => { ++previewGeneration; if (previewTimer !== undefined) clearTimeout(previewTimer) })
watch(sessionId, () => {
  ++previewGeneration
  retainedQuestionIds.value = new Set()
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
      <template v-if="loadState === 'ready'" #actions>
        <ConfigStageRail phase="editor" active-stage="import" :session-ready="true"
          :source-ready="sourceReady" :generation-submitted="configStore.sessionId === sessionId && configStore.jobId !== null"
          :editor-ready="editorReady" :import-session="true"
          :import-done="state?.has_results" @select="selectConfigStage" />
      </template>
    </PageHeader>

    <StatePanel v-if="loadState === 'loading'" kind="loading" title="正在读取导入状态…" />
    <StatePanel v-else-if="loadState === 'not-import'" kind="empty"
      title="这场考试不是已有成绩导入考试"
      description="扫描批改的考试请上传答卷，不走成绩导入。" />
    <StatePanel v-else-if="loadState === 'error'" kind="error"
      title="导入状态暂时无法读取" :description="loadError"
      retry-label="重新加载" @retry="refresh" />

    <template v-else>
      <div class="import-work-head">
        <div><h2>导入已有成绩</h2><p>先核对成绩列与学生对应，再确认保存。</p></div>
        <div class="import-exam-summary">
          <strong>{{ currentSession?.name }}</strong><span>{{ state?.exam_date || '未记录日期' }}</span>
          <AppButton variant="ghost" size="small" @click="selectConfigStage('editor')">返回原卷分值核对</AppButton>
        </div>
      </div>
      <section class="import-section import-upload-section" aria-labelledby="import-upload-title">
        <header class="import-section-heading">
          <div><h2 id="import-upload-title">学生成绩表</h2><p>上传题目得分或学生选项表，先预览列对应和学生成绩。</p></div>
          <span v-if="state?.receipt" class="import-note">上次导入 {{ state.receipt.counts.students }} 名学生 · {{ state.receipt.imported_at.replace('T', ' ') }}</span>
        </header>
        <div class="import-upload-layout" :class="{ 'has-files': uploads.length }">
          <div class="import-upload-actions">
            <div class="import-file-picker" @dragover.prevent @drop.prevent="uploadFiles($event.dataTransfer?.files ?? null)">
              <Upload aria-hidden="true" />
              <div><strong>{{ uploads.length ? '添加本次考试的其他成绩表' : '上传本次考试成绩表' }}</strong><p>拖入文件或点击选择 · XLSX、XLS、CSV · 可多选</p></div>
              <input
                ref="fileInput"
                type="file"
                multiple
                accept=".xlsx,.xls,.csv"
                class="import-file-input"
                :disabled="uploadBusy"
                aria-label="选择成绩表"
                @change="uploadFiles(($event.target as HTMLInputElement).files); ($event.target as HTMLInputElement).value = ''"
              >
              <AppButton variant="secondary" :disabled="uploadBusy" @click="fileInput?.click()">
                {{ uploadBusy ? '正在上传…' : '选择成绩表' }}
              </AppButton>
            </div>
            <p v-if="uploadMessage" class="import-warn" role="alert">{{ uploadMessage }}</p>
          </div>
          <div v-if="uploads.length" class="import-files">
            <p class="import-note import-files-note">总表会读取全部学生行，并按表内班级对应名册。只选总表或分班明细中的一套，避免重复导入。</p>
            <div v-for="upload in uploads" :key="upload.upload_id" class="import-file-group">
              <header class="import-file-heading">
                <TCheckbox :aria-label="`本次导入使用 ${upload.filename}`" :checked="includedUploadIds.has(upload.upload_id)" :disabled="confirming || !!removingId" @change="checked => setIncluded(upload.upload_id, checked)"><FileSpreadsheet aria-hidden="true" /><strong>{{ upload.filename }}</strong></TCheckbox>
                <span class="import-note">{{ upload.sheets.length }} 张工作表</span>
                <AppButton variant="ghost" size="small" :disabled="confirming || !!removingId || state?.receipt?.upload_ids.includes(upload.upload_id)" :title="state?.receipt?.upload_ids.includes(upload.upload_id) ? '已导入成绩的来源文件，保留备查' : '移除上传的文件，电脑上的原文件保留'" @click="removeUpload(upload)"><Trash2 :size="15" aria-hidden="true" />{{ removingId === upload.upload_id ? '正在移除…' : '移除' }}</AppButton>
              </header>
              <div v-for="original in upload.sheets" :key="original.name" class="import-sheet" :class="{ 'import-sheet--ignored': !includedUploadIds.has(upload.upload_id) || sheetMappings[upload.upload_id]?.[original.name]?.ignore }">
                <div v-for="sheet in [displayedSheet(upload.upload_id, original)]" :key="sheet.name" class="import-sheet-row">
                  <TCheckbox class="import-sheet-name" :checked="includedUploadIds.has(upload.upload_id) && !sheetMappings[upload.upload_id]?.[sheet.name]?.ignore" :disabled="!includedUploadIds.has(upload.upload_id) || confirming" :aria-label="`使用工作表 ${sheet.name}`" @change="checked => setSheetMapping(upload.upload_id, sheet.name, { ...sheetMappings[upload.upload_id]?.[sheet.name], ignore: !checked })"><span>{{ sheet.name }}<small>{{ sheetMappings[upload.upload_id]?.[sheet.name]?.ignore ? '已跳过' : '参与预览' }}</small></span></TCheckbox>
                  <span class="import-sheet-type">{{ sheetLabel(sheet) }}</span>
                  <span class="import-sheet-count">{{ sheet.row_count }} 行</span>
                  <div class="import-sheet-class"><span v-if="sheetHasClass(sheet)">全部班级 · 按表内班级</span>
                    <TSelect v-select-input v-else-if="sheetNeedsClass(sheet)" class="app-select" :disabled="!includedUploadIds.has(upload.upload_id) || confirming" :aria-label="`${sheet.name} 对应班级`" :value="sheetClassValue(upload.upload_id, sheet.name)" @change="setSheetClass(upload.upload_id, sheet.name, $event as string)"><TOption value="" :label="sheet.class_hint ? classChoiceLabel(sheet.class_hint) + '（自动）' : '自动对应'" :title="sheet.class_hint ? '自动识别：' + classChoiceLabel(sheet.class_hint) : '全部学生 · 自动对应'" /><TOption v-for="className in rosterClasses" :key="className" :value="className" :label="classChoiceLabel(className)" :title="'补充班级：' + classChoiceLabel(className)" /></TSelect>
                    <span v-else>{{ isSummary(sheet) ? '无需导入' : '按学号 / 姓名对应' }}</span></div>
                  <AppButton variant="ghost" size="small" :disabled="!includedUploadIds.has(upload.upload_id) || confirming" :aria-expanded="editingSheet === sheetKey(upload.upload_id, sheet.name)" @click="editingSheet = editingSheet === sheetKey(upload.upload_id, sheet.name) ? '' : sheetKey(upload.upload_id, sheet.name)">{{ editingSheet === sheetKey(upload.upload_id, sheet.name) ? '收起校正' : '校正表格' }}</AppButton>
                </div>
                <ScoreSheetMappingEditor v-if="editingSheet === sheetKey(upload.upload_id, original.name)" :sheet="displayedSheet(upload.upload_id, original)" :model-value="sheetMappings[upload.upload_id]?.[original.name] ?? {}" @cancel="editingSheet = ''" @update:model-value="setSheetMapping(upload.upload_id, original.name, { ...$event, ignore: false }); editingSheet = ''" />
              </div>
            </div>
          </div>
        </div>
      </section>

      <section v-if="uploads.length" class="import-section" aria-labelledby="import-preview-title">
        <header class="import-preview-heading">
          <h2 id="import-preview-title">导入预览</h2>
          <p v-if="previewLoading" role="status" class="import-check-summary">正在核对成绩表…</p>
          <p v-else-if="previewError" class="import-warn" role="alert">{{ previewError }}</p>
          <p v-else-if="preview" class="import-check-summary" role="status">{{ confirmBlockedReason || '已完成核对，可以确认导入' }}</p>
        </header>
        <template v-if="preview">
          <div v-if="issueGroups.length" class="import-issues" aria-label="导入检查结果">
            <div class="import-issue-triggers">
              <AppButton
                v-for="group in issueGroups" :id="`issue-trigger-${group.key}`" :key="group.key"
                variant="ghost" size="small" class="import-issue-trigger" :class="`import-issue-trigger--${group.level}`"
                :aria-expanded="activeIssueKey === group.key" :aria-controls="`issue-details-${group.key}`"
                @click="activeIssueKey = activeIssueKey === group.key ? '' : group.key"
              ><ChevronRight :size="14" aria-hidden="true" /><span>{{ group.title }}</span><span class="import-issue-count">{{ group.issues.length }} 项</span></AppButton>
            </div>
            <div v-if="activeIssueGroup" :id="`issue-details-${activeIssueGroup.key}`" class="import-issue-details" role="region" :aria-labelledby="`issue-trigger-${activeIssueGroup.key}`">
              <div class="import-issue-messages"><p v-for="(issue, index) in activeIssueGroup.issues" :key="index">{{ issueWhere(issue) }}{{ issue.message }}</p></div>
              <a :href="`#${activeIssueGroup.target}`">{{ activeIssueGroup.target === 'import-students' ? '去处理学生对应' : activeIssueGroup.target === 'import-upload-title' ? '去校正成绩表' : '去核对题目' }} →</a>
            </div>
          </div>

          <template v-if="preview.diff && preview.diff.length">
            <h3>重新导入的变化</h3>
            <div class="import-table-wrap"><table class="app-table">
              <thead>
                <tr><th>学生</th><th>题</th><th>原分 → 新分</th><th></th></tr>
              </thead>
              <tbody>
                <tr v-for="(entry, index) in preview.diff" :key="index">
                  <td>{{ studentNameOf.get(entry.student_id) ?? `学生 ${entry.student_id}` }}</td>
                  <td>{{ diffItemLabel(entry.item_id) }}</td>
                  <td class="is-num">{{ entry.old_score ?? '—' }} → {{ entry.new_score }}</td>
                  <td><span v-if="entry.teacher_edited" class="import-tag">导入后教师改过</span></td>
                </tr>
              </tbody>
            </table></div>
          </template>
          <TCheckbox v-if="preview.has_results" class="import-radio import-replace" v-model="replaceExisting">

            覆盖已有成绩（重新导入会替换本场上次导入的全部成绩）
          </TCheckbox>

          <section id="import-students" class="import-mapping-section" aria-labelledby="import-students-title">
            <header class="import-mapping-heading">
              <h3 id="import-students-title">学生对应</h3>
              <p class="import-student-counts import-note"><span>有成绩 <strong>{{ preview.students.matched }}</strong> 人</span><span>待对应 <strong>{{ unresolvedRows.length }}</strong> 行</span><span>无有效成绩 <strong>{{ preview.students.absent.length }}</strong> 人</span></p>
              <span v-if="!unresolvedRows.length" class="import-good">已完成</span>
            </header>
            <p v-if="unresolvedRows.length" class="import-note">搜索名册中的姓名或学号完成对应；与本次考试无关的行可跳过。</p>
            <div v-if="unresolvedRows.length" class="import-student-headings" aria-hidden="true"><span>表中学生 · 需要处理</span><span>来源</span><span>对应到名册</span></div>
            <ul v-if="unresolvedRows.length" class="import-student-list" aria-label="待对应的学生">
              <li v-for="row in unresolvedRows" :key="row.row_key" class="import-student-row">
                <div class="import-student-identity">
                  <strong>{{ row.name || '姓名为空' }}</strong><span>{{ row.class ? `${row.class} 班` : '未填写班级' }}</span>
                  <p>{{ ROW_REASON_LABELS[row.reason] ?? row.reason }}</p>
                </div>
                <div class="import-student-source"><span class="import-source-name" :title="filenameOf(row.row_key)">{{ filenameOf(row.row_key) }}</span><small>{{ row.sheet }} · 第 {{ row.row }} 行</small></div>
                <div class="import-student-match">
                  <StudentMatchSelect
                    class="import-student-picker"
                    :model-value="studentOverrides[row.row_key] ?? undefined"
                    :students="studentChoices.get(row.row_key) ?? roster"
                    placeholder="搜索姓名 / 学号 / 班级"
                    :aria-label="`${row.name || '姓名为空'} 对应学生`"
                    @update:model-value="setOverride(row.row_key, $event === undefined ? '' : String($event))"
                  />
                  <AppButton variant="ghost" size="small" :aria-label="`跳过 ${row.name || '姓名为空'} 所在行`" @click="setOverride(row.row_key, '__skip__')">跳过此行</AppButton>
                </div>
              </li>
            </ul>
            <div v-if="overrideRows.length || absentGroups.length" class="import-student-summaries">
            <details v-if="overrideRows.length" class="import-student-details"><summary>已手动处理 {{ overrideRows.length }} 行 · 可撤销</summary><div v-for="row in overrideRows" :key="row.key" class="import-override"><span>{{ filenameOf(row.key) }} · {{ row.location }} 行</span><strong>{{ row.value === null ? '已跳过' : studentNameOf.get(row.value) }}</strong><AppButton variant="ghost" size="small" @click="setOverride(row.key, '')">撤销</AppButton></div></details>
            <details v-if="absentGroups.length" class="import-student-details"><summary>无有效成绩 {{ preview.students.absent.length }} 人 · 查看名单</summary><p class="import-note">这些学生不记为 0 分。请核对缺考、未扫和表中未找到的名单。</p><div v-for="group in absentGroups" :key="group.reason" class="import-absent-group"><strong>{{ group.label }} · {{ group.students.length }} 人</strong><p>{{ group.students.map(student => `${student.name}（${student.class_name} 班）`).join('、') }}</p></div></details>
            </div>
            <p v-if="Object.keys(preview.students.skipped_by_class).length" class="import-note">名册外班级已跳过：{{ Object.entries(preview.students.skipped_by_class).map(([name, count]) => `${name} 班 ${count} 行`).join('、') }}</p>
          </section>

          <section id="import-questions" class="import-mapping-section" aria-labelledby="import-questions-title">
            <header class="import-mapping-heading"><div><h3 id="import-questions-title">题目对应</h3><p class="import-note">共 {{ mappingQuestions.length }} 题 · {{ attentionQuestions.length ? `${attentionQuestions.length} 题需核对处理方式或满分依据` : '均已按列对应' }}</p></div><AppButton variant="ghost" size="small" @click="showAllMapping = !showAllMapping">{{ showAllMapping ? '只看本轮核对题' : `查看全部 ${mappingQuestions.length} 题` }}</AppButton></header>
          <div v-if="orderedQuestionGroups.length" class="import-question-groups">
            <section v-for="entry in orderedQuestionGroups" :key="entry.key" class="import-question-group" :aria-labelledby="entry.kind === 'combined' ? `import-group-${entry.group.group_id}` : `import-question-${entry.question.question_id}`">
              <template v-if="entry.kind === 'combined'">
                <header class="import-question-heading"><h4 :id="`import-group-${entry.group.group_id}`">{{ entry.group.label }}</h4><span class="import-note">合并给分</span></header>
                <p class="import-group-members">包含 {{ entry.group.question_ids.map(questionNumber).join('、') }} 题</p>
                <div class="import-question-table-wrap"><table class="app-table import-combined-table" :aria-label="`${entry.group.label} 合并给分统计`">
                  <thead><tr><th scope="col" class="is-num">满分（分）</th><th scope="col" class="is-num">满分人数</th><th scope="col" class="is-num">0 分人数</th><th scope="col" class="is-num">中间分人数</th></tr></thead>
                  <tbody><tr><td class="is-num">{{ entry.group.max_score ?? '待确定' }}</td><td class="is-num">{{ entry.group.counts.full }}</td><td class="is-num">{{ entry.group.counts.zero }}</td><td class="is-num">{{ entry.group.counts.intermediate + entry.group.counts.derived }}</td></tr></tbody>
                </table></div>
                <p class="import-question-note">满分和 0 分计入掌握度，中间分只计入总分和排名。</p>
              </template>
              <template v-else>
                <header class="import-question-heading">
                  <h4 :id="`import-question-${entry.question.question_id}`">第 {{ questionNumber(entry.question.question_id) }} 题</h4>
                  <div v-if="entry.question.choice === 'parts' || (entry.question.choice === 'whole' && canChooseParts(entry.question.columns))" class="import-question-choices" role="group" :aria-label="`第 ${questionNumber(entry.question.question_id)} 题导入方式`">
                    <TRadio class="import-radio" :name="`part-${entry.question.question_id}`" :checked="entry.question.choice === 'parts'" @change="partChoices = { ...partChoices, [entry.question.question_id]: 'parts' }">按小问</TRadio>
                    <TRadio class="import-radio" :name="`part-${entry.question.question_id}`" :checked="entry.question.choice === 'whole'" @change="partChoices = { ...partChoices, [entry.question.question_id]: 'whole' }">按整题</TRadio>
                  </div>
                  <span v-else class="import-note">{{ CHOICE_LABELS[entry.question.choice] ?? entry.question.choice }}</span>
                  <span v-if="entry.question.status === 'needs_confirm'" class="import-question-attention">待核对</span>
                </header>
                <div class="import-question-table-wrap"><table class="app-table import-question-table" :aria-label="`第 ${questionNumber(entry.question.question_id)} 题对应明细`">
                  <colgroup><col class="import-column-source"><col class="import-column-item"><col class="import-column-max"><col class="import-column-observed"></colgroup>
                  <thead><tr><th scope="col">成绩表列</th><th scope="col">评分项</th><th scope="col" class="is-num">满分（分）</th><th scope="col" class="is-num">表中最高（分）</th></tr></thead>
                  <tbody>
                    <tr v-for="item in entry.question.items" :key="item.item_id">
                      <td>{{ itemColumns(entry.question, item.item_id) }}</td>
                      <th scope="row">{{ partLabel(item.item_id).replace(/^（(.+)）$/, '小问$1') }}</th>
                      <td class="is-num">
                        <input
                          class="app-input import-max__input" type="number" min="0" step="0.5"
                          :aria-label="`第 ${questionNumber(entry.question.question_id)} 题${partLabel(item.item_id) === '整题' ? '' : partLabel(item.item_id)} 满分`"
                          :value="itemMaxInputs[item.item_id] ?? (item.max_score !== null ? String(item.max_score) : '')"
                          :placeholder="itemMaxInputs[item.item_id] === undefined && item.suggested_max !== null ? `最高 ${item.suggested_max}` : ''"
                          @change="itemMaxInputs = { ...itemMaxInputs, [item.item_id]: ($event.target as HTMLInputElement).value }"
                        >
                      </td>
                      <td class="is-num" :class="{ 'import-observed--over': observedExceedsMax(item) }">{{ item.observed_max ?? '—' }}</td>
                    </tr>
                  </tbody>
                </table></div>
                <div class="import-question-notes">
                  <details v-if="entry.question.choice === 'parts'" class="import-question-evidence">
                    <summary :aria-label="`第 ${questionNumber(entry.question.question_id)} 题满分依据与校验`">满分依据与校验</summary>
                    <div class="import-question-evidence-lines">
                      <p v-for="note in maxSourceNotes(entry.question)" :key="note" class="import-question-note">{{ note }}</p>
                      <p v-if="parentCheckColumns(entry.question)" class="import-question-note">整题列 {{ parentCheckColumns(entry.question) }} 仅用于核对小问合计。</p>
                    </div>
                  </details>
                  <template v-else>
                    <p v-for="note in maxSourceNotes(entry.question)" :key="note" class="import-question-note">{{ note }}</p>
                  </template>
                  <p v-if="entry.question.status === 'needs_confirm'" class="import-question-note import-question-attention">请核对成绩表小问与原卷是否对应；确认一致后可按小问导入。</p>
                </div>
              </template>
            </section>
          </div>
          <div class="import-mapping-totals"><span>评分依据满分合计 <strong>{{ preview.proposed_rubric_total ?? '待确定' }}</strong> 分</span><span>表中最高分合计 <strong>{{ observedTotal }}</strong> 分</span></div>
          <div v-if="preview.section_checks.length" class="import-section-checks">
            <p v-for="check in preview.section_checks" :key="check.label" class="import-note">{{ sectionCheckText(check) }}</p>
          </div>
          </section>
        </template>
      </section>

      <section v-if="uploads.length" class="import-section import-confirm" aria-labelledby="import-confirm-title">
        <header class="import-confirm__heading">
          <h2 id="import-confirm-title">确认导入</h2>
        <div class="import-confirm__bar">
          <AppButton
            variant="primary"
            :disabled="!canConfirm"
            @click="confirm"
          >{{ confirming ? '正在导入…' : '确认导入' }}</AppButton>
          <span v-if="confirmBlockedReason && !confirming" class="import-note">{{ confirmBlockedReason }}</span>
        </div>
        </header>
        <FeedbackBanner v-if="confirmResult" tone="success"
          :description="`已导入 ${confirmResult.imported_students} 名学生、${confirmResult.teacher_final_items} 个评分项${confirmResult.absent_students ? `，另有 ${confirmResult.absent_students} 人无有效成绩` : ''}。`" />
        <div v-if="confirmResult" class="import-links">
          <a href="/results">去成绩中心查看 →</a>
          <a href="/knowledge-overview">去学情总览 →</a>
        </div>
        <FeedbackBanner v-if="staleNotice" tone="warning" :description="staleNotice" />
        <FeedbackBanner v-if="confirmError" tone="error" :description="confirmError" />

      </section>
      <details class="import-section import-cards">
        <summary>答题卡 <span>可选 · 按学生与题号查看</span></summary>
        <ImportAnswerCards :key="sessionId" :session-id="sessionId" :question-ids="mappingQuestions.map(q => q.question_id)" />
      </details>
    </template>
  </article>
</template>

<style scoped>
.import-scores { padding-bottom: var(--space-8); }
.import-work-head { margin-inline: var(--page-inset-x); }
.import-section { margin: 0 var(--page-inset-x) var(--space-5); padding: var(--space-5) var(--space-6); border: var(--border-width) solid var(--color-border-default); border-radius: var(--radius-control); background: var(--color-bg-surface); }
.import-section .import-section-heading h2 { margin: 0; }
.import-upload-section { container: import-upload / inline-size; }
.import-upload-layout { display: grid; gap: var(--space-4) var(--space-6); align-items: start; }
.import-upload-actions, .import-files { min-width: 0; }
.import-files { container: import-files / inline-size; }
.import-section .import-file-picker { margin: 0; }
.import-table-wrap { width: 100%; overflow-x: auto; }
.import-section .app-table { width: 100%; min-width: 640px; }
.import-section .app-table :is(th, td) { overflow-wrap: anywhere; }
.import-cards summary { display: flex; align-items: baseline; flex-wrap: wrap; gap: var(--space-3); cursor: pointer; font-weight: var(--font-weight-medium); }
.import-cards summary span { color: var(--color-text-secondary); font-size: var(--font-size-caption); font-weight: var(--font-weight-regular); }
.import-cards :deep(.import-originals) { margin: 0; border: 0; }
.import-cards :deep(.import-originals > h2) { display: none; }
.import-section h2 { margin: 0 0 var(--space-3); }
.import-section h3 { margin: var(--space-4) 0 var(--space-2); }
.import-hint { color: var(--color-text-secondary); margin: 0 0 var(--space-2); }
.import-note { color: var(--color-text-secondary); font-size: var(--font-size-caption); margin: 4px 0 0; }
.import-warn { color: var(--color-warning); margin: var(--space-2) 0 0; }
.import-upload-bar { display: flex; align-items: center; gap: var(--space-3); margin-bottom: var(--space-3); }
.import-radio { display: inline-flex; align-items: center; gap: 4px; margin-right: var(--space-3); white-space: nowrap; }
.import-replace { display: flex; align-items: flex-start; margin-top: var(--space-3); white-space: normal; }
.import-max__input { --app-control-height: var(--control-height-small); width: 4.25rem; max-width: 100%; min-height: var(--control-height-small); text-align: end; }
.import-observed--over { color: var(--color-danger); font-weight: var(--font-weight-semibold); }
.import-tag { background: var(--color-warning-subtle); color: var(--color-warning); border-radius: 4px; padding: 1px 6px; font-size: var(--font-size-caption); }
.import-links { display: flex; gap: var(--space-4); margin: var(--space-2) 0 var(--space-3); }
.import-file-input { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
.import-link { border: none; background: none; padding: 0; color: var(--color-primary); cursor: pointer; font: inherit; }
.import-link:hover { text-decoration: underline; }
.import-confirm {
  position: sticky;
  bottom: 0;
  z-index: 10;
  margin-bottom: var(--space-5);
  padding: var(--space-3) var(--space-4);
  border-top: var(--border-width-thin) solid var(--color-border-subtle);
  background: var(--color-bg-surface);
}
.import-confirm__heading { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: var(--space-3); }
.import-confirm__heading h2 { margin: 0; font-size: var(--font-size-h3); }
.import-confirm__bar { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-3); }
.import-confirm__bar .import-note { order: -1; }
.import-confirm :deep(.feedback-banner) { margin-top: var(--space-3); }
@media (max-width: 720px) {
  .import-section { padding: var(--space-4); }
  .import-links { flex-wrap: wrap; }
}

.import-files-note { margin: 0 0 var(--space-3); }
.import-file-group { border-block-start: 1px solid var(--color-border-default); }
.import-file-heading { display: flex; align-items: center; gap: var(--space-3); padding-block: var(--space-3); }
.import-file-heading label { display: flex; align-items: center; gap: var(--space-3); flex: 1; min-width: 0; }
.import-file-heading strong { overflow-wrap: anywhere; font-size: var(--font-size-dense); font-weight: var(--font-weight-medium); }
.import-file-heading svg { flex: none; width: 18px; height: 18px; color: var(--color-text-secondary); }
.import-file-heading .app-button, .import-file-heading > span { flex: none; }
.import-sheet-row { display: grid; grid-template-columns: minmax(9rem, 1.4fr) minmax(7rem, 1fr) 4rem minmax(11rem, 1.2fr) auto; gap: var(--space-4); align-items: center; padding: var(--space-2) var(--space-3); margin-inline-start: var(--space-5); border-block-start: 1px solid var(--color-border-subtle); font-size: var(--font-size-dense); }
.import-sheet-name { display: flex; gap: var(--space-3); align-items: center; min-width: 0; }
.import-sheet-name small { display: block; color: var(--color-text-secondary); font-size: var(--font-size-caption); margin-top: var(--space-1); }
.import-sheet-count { text-align: end; font-variant-numeric: tabular-nums; color: var(--color-text-secondary); }
.import-sheet-class, .import-sheet-type { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.import-sheet-class .app-input { width: 100%; }
.import-sheet--ignored .import-sheet-row { background: var(--color-bg-subtle); }
.import-preview-heading { display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--space-2) var(--space-4); margin-bottom: var(--space-3); }
.import-section .import-preview-heading h2 { margin: 0; }
.import-check-summary { font-size: var(--font-size-caption); color: var(--color-text-secondary); margin: 0; }
.import-issues { margin-block: var(--space-3) var(--space-4); }
.import-issue-triggers { display: flex; flex-wrap: wrap; gap: var(--space-2) var(--space-3); }
.import-issue-trigger :deep(.app-button__label) { gap: var(--space-2); }
.import-issue-trigger svg { flex: none; }
.import-issue-trigger[aria-expanded="true"] { background: var(--color-bg-subtle); }
.import-issue-trigger[aria-expanded="true"] svg { transform: rotate(90deg); }
.import-issue-count { font-variant-numeric: tabular-nums; font-weight: var(--font-weight-regular); }
.import-issue-trigger--block { color: var(--color-danger); background: var(--color-danger-subtle); }
.import-issue-trigger--warn { color: var(--color-warning); }
.import-issue-details { margin-top: var(--space-2); padding: var(--space-3); background: var(--color-bg-subtle); border-radius: var(--radius-control); font-size: var(--font-size-caption); }
.import-issue-messages { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 24rem), 1fr)); gap: var(--space-2) var(--space-6); max-height: 18rem; overflow: auto; }
.import-issue-messages p { margin: 0; line-height: var(--line-height-body); overflow-wrap: anywhere; }
.import-issue-details a { display: inline-block; margin-top: var(--space-2); color: var(--color-accent); text-underline-offset: 3px; }
.import-mapping-section { container: import-mapping / inline-size; padding-block: var(--space-4); border-block-start: 1px solid var(--color-border-default); scroll-margin-top: 8rem; }
.import-mapping-heading, .import-mapping-heading > div { display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--space-2) var(--space-4); }
.import-mapping-heading { margin-bottom: var(--space-3); }
.import-section .import-mapping-heading h3, .import-mapping-heading .import-note { margin: 0; }
.import-good { color: var(--color-success); font-size: var(--font-size-caption); }
.import-student-counts { display: flex; flex-wrap: wrap; gap: var(--space-3); }
.import-student-counts strong { font-weight: var(--font-weight-medium); color: var(--color-text-primary); font-variant-numeric: tabular-nums; }
.import-student-list { list-style: none; padding: 0; margin: 0; }
.import-student-headings, .import-student-row { display: grid; grid-template-columns: minmax(10rem, .9fr) minmax(10rem, 1fr) minmax(19rem, 1.3fr); gap: var(--space-5); align-items: center; }
.import-student-headings { margin-top: var(--space-3); padding-block: var(--space-2); border-bottom: var(--border-width) solid var(--color-border-strong); color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.import-student-row { padding-block: var(--space-3); }
.import-student-row + .import-student-row { border-top: var(--border-width) solid var(--color-border-subtle); }
.import-student-identity { display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--space-1) var(--space-2); font-size: var(--font-size-dense); }
.import-student-identity > span, .import-student-identity p, .import-student-source { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.import-student-identity p { flex-basis: 100%; margin: 0; }
.import-student-source { min-width: 0; }
.import-student-source small { font-size: inherit; }
.import-source-name { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.import-student-match { display: flex; align-items: center; gap: var(--space-2); min-width: 0; }
.import-student-picker { min-width: 0; flex: 1; }
.import-student-summaries { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 24rem), 1fr)); gap: var(--space-4); align-items: start; }
.import-student-details { font-size: var(--font-size-dense); min-width: 0; }
.import-student-details summary { padding-block: var(--space-2); cursor: pointer; }
.import-absent-group { display: grid; grid-template-columns: auto 1fr; gap: var(--space-3); padding-block: var(--space-2); font-size: var(--font-size-caption); }
.import-absent-group p { margin: 0; color: var(--color-text-secondary); line-height: var(--line-height-body); }
.import-section-checks { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 24rem), 1fr)); gap: var(--space-2) var(--space-6); margin-top: var(--space-3); }
.import-section-checks .import-note { margin: 0; }
.import-override { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); font-size: var(--font-size-caption); }
.import-override > span { flex: 1; overflow-wrap: anywhere; }
.import-question-groups { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--space-3) var(--space-6); align-items: start; margin-bottom: var(--space-3); }
.import-question-group { min-width: 0; padding-top: var(--space-2); border-top: var(--border-width) solid var(--color-border-strong); }
.import-question-heading { display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--space-1) var(--space-3); margin-bottom: var(--space-1); }
.import-question-heading h4 { margin: 0; font-size: var(--font-size-dense); font-weight: var(--font-weight-semibold); }
.import-question-heading .import-note { margin: 0; }
.import-question-choices { display: flex; gap: var(--space-3); font-size: var(--font-size-caption); }
.import-question-choices .import-radio { margin: 0; }
.import-question-attention { color: var(--color-warning); font-size: var(--font-size-caption); }
.import-question-table-wrap { width: 100%; overflow-x: auto; }
.import-section :is(.import-question-table, .import-combined-table) { table-layout: fixed; min-width: 22rem; }
.import-section :is(.import-question-table, .import-combined-table) :is(th, td) { padding: var(--space-1) var(--space-2); }
.import-section .import-question-table tbody :is(th, td) { padding-block: var(--space-1); }
.import-question-table .import-column-max { background: var(--color-accent-subtle); }
.import-question-table .import-column-source { width: 28%; }
.import-question-table .import-column-item { width: 18%; }
.import-question-table .import-column-max { width: 24%; }
.import-question-table .import-column-observed { width: 30%; }
.import-question-table tbody th { font-weight: var(--font-weight-medium); }
.import-question-notes { display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--space-1) var(--space-3); margin-top: var(--space-1); }
.import-question-evidence { min-width: 0; font-size: var(--font-size-caption); }
.import-question-evidence[open] { flex-basis: 100%; }
.import-question-evidence summary { min-height: var(--control-height-small); line-height: var(--control-height-small); color: var(--color-accent); cursor: pointer; }
.import-question-evidence-lines { display: grid; gap: var(--space-1); margin-block: var(--space-1); }
.import-question-note, .import-group-members { color: var(--color-text-secondary); font-size: var(--font-size-caption); line-height: var(--line-height-body); margin: 0; }
.import-question-note.import-question-attention { color: var(--color-warning); }
.import-group-members { margin-bottom: var(--space-2); }
.import-question-table-wrap + .import-question-note { margin-top: var(--space-2); }
.import-mapping-totals { display: flex; flex-wrap: wrap; gap: var(--space-2) var(--space-6); padding-top: var(--space-3); border-top: var(--border-width) solid var(--color-border-default); font-size: var(--font-size-dense); }
.import-mapping-totals strong { font-variant-numeric: tabular-nums; }
@container import-upload (min-width: 56rem) {
  .import-upload-layout.has-files { grid-template-columns: 18rem minmax(0, 1fr); }
  .has-files .import-file-picker { display: grid; grid-template-columns: 24px minmax(0, 1fr); align-content: start; gap: var(--space-3); padding: var(--space-4); }
  .has-files .import-file-picker > .app-button { grid-column: 2; justify-self: start; margin-inline-start: 0; }
}
@container import-files (max-width: 50rem) {
  .import-sheet-row { grid-template-columns: minmax(8rem, 1fr) 8rem 4rem auto; gap: var(--space-2); }
  .import-sheet-class { grid-column: 1 / 4; grid-row: 2; }
  .import-sheet-row > .app-button { grid-column: 4; grid-row: 1 / 3; }
}
@container import-files (max-width: 34rem) {
  .import-file-heading { flex-wrap: wrap; }
  .import-file-heading label { flex-basis: calc(100% - 5rem); }
  .import-file-heading > span { display: none; }
  .import-sheet-row { margin-inline-start: 0; grid-template-columns: minmax(6rem, 1fr) 5rem auto; }
  .import-sheet-type { grid-column: 1; grid-row: 2; }
  .import-sheet-class { grid-column: 1 / 3; grid-row: 3; }
  .import-sheet-count { grid-column: 2; grid-row: 1; }
  .import-sheet-row > .app-button { grid-column: 3; grid-row: 1 / 4; }
}
@container import-mapping (min-width: 54rem) {
  .import-question-groups { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container import-mapping (min-width: 82rem) {
  .import-question-groups { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 1100px) {
  .import-student-headings { display: none; }
  .import-student-row { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: var(--space-2) var(--space-4); }
  .import-student-match { grid-column: 1 / -1; max-width: 32rem; }
}
@media (max-width: 720px) {
  .import-student-row { grid-template-columns: minmax(0, 1fr); }
  .import-student-match { max-width: none; }
  .import-absent-group { grid-template-columns: 1fr; gap: var(--space-1); }
}

</style>
