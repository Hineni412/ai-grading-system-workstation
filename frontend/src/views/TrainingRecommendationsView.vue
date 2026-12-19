<script setup lang="ts">
import AppHelpTooltip from '../components/design-system/AppHelpTooltip.vue'
import TSelect from '../components/design-system/AppSelect.vue'
import { Option as TOption } from 'tdesign-vue-next'
import { vSelectInput } from '../lib/utils'
import SemesterPrompt from '../components/knowledge-training/SemesterPrompt.vue'
import { formatClassName as classLabel } from '../utils/class-label'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { useResizeObserver } from '@vueuse/core'
import { useRoute, useRouter, RouterLink } from 'vue-router'

import type { GraphQueryInput } from '../api/graph'
import { useSemesterPublication } from '../features/evidence-scope/use-semester-publication'
import { fetchStudents, type StudentSummary } from '../api/students'
import { knowledgeLeafLabel } from '../api/question-bank'
import {
  trainingApi,
  type TrainingDiagnosis, type TrainingPaperDiagnosis, type TrainingReadDiagnosis, type TrainingReadStudent,
  type TrainingGroupingRequest,
  type TrainingQuestionSourceFilters,
  type TrainingExamScopeRequest,
  type TrainingStudentScopeRequest,
  type StandingTier,
} from '../api/training'
import StudentPicker from '../components/knowledge-training/StudentPicker.vue'
import KnowledgeRangeList from '../components/knowledge-training/KnowledgeRangeList.vue'
import StudentQuickView from '../components/knowledge-training/StudentQuickView.vue'
import KnowledgeTrainingTabs from '../components/knowledge-training/KnowledgeTrainingTabs.vue'
import PaperSettingsPanel from '../components/knowledge-training/PaperSettingsPanel.vue'
import PersonalizedRecommendationDraft from '../components/training/PersonalizedRecommendationDraft.vue'
import AppButton from '../components/design-system/AppButton.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import BackButton from '../components/design-system/BackButton.vue'
import StepProgress, { type StepProgressStep } from '../components/design-system/StepProgress.vue'
import { loadEvidenceScope, saveEvidenceScope, semesterEvidenceQuery } from '../features/evidence-scope/session'
import { loadPaperSelectionSession, savePaperSelectionSession, resolvePaperScope, selectedPracticeRange, DEFAULT_TRAINING_RULES, DEFAULT_HANDOUT_RULES, EMPTY_SOURCE_FILTERS, validPaperQuestionCount, type PracticeRules, type AdoptedChapterGroup, type ChapterGroupEditor, type ChapterGroupSort } from '../features/training/paper-selection-session'
import '../styles/training-recommendations.css'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useTrainingStore } from '../stores/training'
import { useMasteryOverviewStore } from '../stores/mastery-overview'

type ReferenceState = 'loading' | 'ready' | 'error'
type TrainingMode = 'setup' | 'paper'

const route = useRoute()
const router = useRouter()
const curriculumScope = useCurriculumScopeStore()
let initialVolumePending = curriculumScope.loadState !== 'ready'
const training = useTrainingStore()
const mastery = useMasteryOverviewStore()

// 出卷勾选与设置随会话暂存：切页签回来后无需重新勾选，
// 草稿指纹才能对上并自动恢复上次生成的草稿。
const savedPaperSelection = loadPaperSelectionSession()
const legacyGroupScope = route.query.pick === 'groups' || route.query.mode === 'chapter' || Boolean(savedPaperSelection?.adoptedGroup)
const rangeInitialized = ref(savedPaperSelection?.rangeSelectionVersion === 1 || savedPaperSelection?.scopeMode === 'focused')
const students = ref<StudentSummary[]>([])
const referenceState = ref<ReferenceState>('loading')
const selectedTargetKeys = ref<string[]>(savedPaperSelection?.targetKeys ?? [])
const selectedRangeKeys = ref<string[]>(savedPaperSelection?.rangeKeys ?? [])
const purpose = ref<'training' | 'handout' | 'wrong_book'>(savedPaperSelection?.purpose ?? 'training')
const selectedStudentIds = ref<string[]>(savedPaperSelection?.selectedStudentIds ?? [])
const trainingRules = ref<PracticeRules>({ ...DEFAULT_TRAINING_RULES, ...savedPaperSelection?.trainingRules })
const handoutRules = ref<PracticeRules>({ ...DEFAULT_HANDOUT_RULES, ...savedPaperSelection?.handoutRules })
const initialRules = purpose.value === 'handout' ? handoutRules.value : trainingRules.value
const sourceFilters = ref<TrainingQuestionSourceFilters>(initialRules.sourceFilters ?? EMPTY_SOURCE_FILTERS)
const maxConsolidationQuestions = ref(initialRules.maxConsolidationQuestions)
const maxUnmeasuredQuestions = ref(initialRules.maxUnmeasuredQuestions)
const lossStepMatching = ref(initialRules.lossStepMatching)
const wrongBookSessionIds = ref<number[] | null>(savedPaperSelection?.wrongBook?.sessionIds ?? null)
const wrongBookJobId = ref<number | null>(savedPaperSelection?.wrongBook?.jobId ?? null)
const wrongBookFormat = ref<'pdf' | 'docx'>(savedPaperSelection?.wrongBook?.format ?? 'docx')
const includeSourceLabel = ref(savedPaperSelection?.wrongBook?.includeSourceLabel !== false)
const includeAnswerSpace = ref(savedPaperSelection?.wrongBook?.includeAnswerSpace !== false)
const filterCurrentNeeds = ref(savedPaperSelection?.wrongBook?.filterCurrentNeeds !== false)
const quickStudent = shallowRef<TrainingReadStudent | null>(null)
const quickOpen = ref(false)
function showStudent(student: TrainingReadStudent) { quickStudent.value = student; quickOpen.value = true }
function chooseWrongBook(studentId: string) { selectedStudentIds.value = [studentId]; purpose.value = 'wrong_book'; quickOpen.value = false }
const maxQuestionsPerSkill = ref(initialRules.maxQuestionsPerSkill)
const maxWrittenQuestions = ref(initialRules.maxWrittenQuestions)
const recentActivityCount = ref(initialRules.recentActivityCount)
const recentHandoutDays = ref(initialRules.recentHandoutDays)
const questionCount = ref(initialRules.questionCount)
const teachingProgressChapterId = ref(savedPaperSelection?.teachingProgressChapterId ?? '')
const scopeMode = ref<'comprehensive' | 'focused'>(savedPaperSelection?.scopeMode ?? 'comprehensive')
const individualScope = computed(() => selectedPracticeRange(curriculumScope.selectedVolume, selectedRangeKeys.value))
const learnedScope = computed(() => resolvePaperScope(curriculumScope.selectedVolume,
  selectedStudentIds.value.length ? selectionDiagnosis.value : training.diagnosis,
  [], teachingProgressChapterId.value, 'comprehensive'))
const targetNames = computed(() => adoptedGroup.value ? [] : selectedTargetKeys.value.map(key =>
  knowledgeLeafLabel((training.diagnosis?.knowledge_catalog ?? []).find(node => node.knowledge_key === key)?.knowledge_point ?? key)))
const difficultyMax = ref(initialRules.difficultyMax)
const progressChapters = computed(() => (curriculumScope.selectedVolume ? [curriculumScope.selectedVolume] : curriculumScope.volumes)
  .flatMap(volume => volume.chapters.map(chapter => ({ id: chapter.id, label: `${volume.label} · ${chapter.label}` }))))
watch(progressChapters, (chapters) => {
  if (curriculumScope.loadState === 'ready' && teachingProgressChapterId.value
    && !chapters.some(chapter => chapter.id === teachingProgressChapterId.value)) teachingProgressChapterId.value = ''
})
const excludeCurrentOriginals = ref(savedPaperSelection?.excludeCurrentOriginals ?? true)
const paperMode = ref<'individual' | 'shared'>(savedPaperSelection?.paperMode ?? 'individual')
const chapterKey = ref(savedPaperSelection?.chapterKey ?? '')
const sectionKey = ref(savedPaperSelection?.sectionKey ?? '')
const chapterScope = ref<GraphQueryInput | undefined>(savedPaperSelection?.chapterScope)
const groupSort = ref<ChapterGroupSort>(savedPaperSelection?.groupSort ?? 'size')
const groupEditor = ref<ChapterGroupEditor | null>(savedPaperSelection?.groupEditor ?? null)
const adoptedGroup = ref<AdoptedChapterGroup | null>(savedPaperSelection?.adoptedGroup ?? null)
const arrangements = ref<AdoptedChapterGroup[]>(savedPaperSelection?.arrangements ?? [])
const groupMessage = ref('')
const groupChecking = ref(false)
type PaperSource = { kind: 'idle' } | { kind: 'loading'; key: string }
  | { kind: 'ready'; key: string; basis: TrainingReadDiagnosis; diagnosis: TrainingDiagnosis | TrainingPaperDiagnosis; pending: boolean } | { kind: 'error'; key: string }
const paperSource = shallowRef<PaperSource>({ kind: 'idle' })
const paperSourceReading = ref(false)
const paperSourceError = ref(false)
let paperSourceController: AbortController | null = null
const draftContext = ref<{ mode: 'individual' | 'shared'; studentCount: number; questionCount: number; difficultyMax: number; purpose: 'training' | 'handout' } | null>(null)
const workflowStage = ref<'diagnosis' | 'draft' | 'wps' | 'scan'>('diagnosis')
const draftRequestState = ref<'idle' | 'loading' | 'ready' | 'error' | 'editing'>('idle')
const paperDraft = ref<{ generate: () => Promise<void>; selectWorkspaceStep: (id: string) => void; focusReturnPoint: () => void } | null>(null)
const draftWorkspace = ref<{ steps: StepProgressStep[]; current: string; revision: number } | null>(null)
const draftOpen = computed(() => trainingMode.value === 'paper' && draftContext.value !== null)
const workspace = ref<HTMLElement | null>(null)
const pageHeader = computed(() => workspace.value?.querySelector<HTMLElement>('.knowledge-training-header') ?? null)
const pageHeaderHeight = ref(0)
useResizeObserver(pageHeader, () => {
  pageHeaderHeight.value = pageHeader.value?.getBoundingClientRect().height ?? 0
})
const returnFocus = computed(() => route.query.focus === 'scan' || route.query.focus === 'review' || route.query.focus === 'publish' ? route.query.focus : undefined)
async function consumeReturnFocus() {
  const query = { ...route.query }
  delete query.focus
  await router.replace({ query })
  await nextTick()
  paperDraft.value?.focusReturnPoint()
}
const draftBack = computed(() => route.query.from === 'workbench'
  ? { to: '/workbench', label: '工作台' }
  : route.query.from === 'papers'
    ? { to: { path: '/training/papers', query: { item: route.query.draft } }, label: '训练卷' }
    : { to: paperBackTarget.value, label: '出训练' })
let studentsController: AbortController | null = null

const trainingMode = computed<TrainingMode>(() => route.query.mode === 'paper' ? 'paper' : 'setup')
const openingDraft = computed(() => trainingMode.value === 'paper' && typeof route.query.draft === 'string' && !draftOpen.value)
const publicationPending = computed(() => training.publicationPending
  || (trainingMode.value === 'paper' && paperSource.value.kind === 'ready'
    && paperSource.value.key === paperSourceKey.value && paperSource.value.basis === training.diagnosis && paperSource.value.pending))
const sourceReading = computed(() => training.analysisState === 'loading'
  || (trainingMode.value === 'paper' && paperSourceReading.value))
const targetLabel = computed(() => (paperDiagnosis.value ?? training.diagnosis)?.target_kind === 'type' ? '题型' : (paperDiagnosis.value ?? training.diagnosis)?.target_kind === 'knowledge' ? '知识点' : (paperDiagnosis.value ?? training.diagnosis)?.target_kind === 'mixed' ? '训练目标' : '关键步骤')
const pageCopy = computed(() => trainingMode.value === 'paper' ? { title: '出卷与回收' } : { title: '知识与训练' })
const trainingPageTitle = computed(() => {
  if (!draftOpen.value) return pageCopy.value.title
  if (draftWorkspace.value?.current === 'review') return '审核题目'
  const handout = draftContext.value?.purpose === 'handout'
  if (draftWorkspace.value?.current === 'print') return handout ? '导出讲义' : '打印试卷'
  return handout ? '讲义' : '训练卷'
})

const selectedStudentCount = computed(() => training.diagnosis?.students.length ?? 0)
const sharedStudentCount = computed(() => adoptedGroup.value?.memberIds.length ?? selectedStudentIds.value.length)
const paperStudentCount = computed(() => paperMode.value === 'shared' ? sharedStudentCount.value : selectedStudentIds.value.length)
const selectionDiagnosis = computed<TrainingReadDiagnosis | null>(() => {
  const diagnosis = training.diagnosis
  if (!diagnosis) return null
  const ids = paperMode.value === 'shared' && adoptedGroup.value ? adoptedGroup.value.memberIds : selectedStudentIds.value
  const selected = new Set(ids)
  if ('response_mode' in diagnosis) return { ...diagnosis, scope: { mode: 'selected', student_ids: [...ids] },
    students: diagnosis.students.filter(student => selected.has(student.student_id)) }
  return { ...diagnosis, scope: { mode: 'selected', student_ids: [...ids] },
    students: diagnosis.students.filter(student => selected.has(student.student_id)) }
})
const paperDiagnosis = computed<TrainingDiagnosis | TrainingPaperDiagnosis | null>(() => {
  const source = paperSource.value
  if (source.kind !== 'ready' || source.key !== paperSourceKey.value || source.basis !== training.diagnosis
    || !training.hasCurrentDiagnosis) return null
  const ids = paperMode.value === 'shared' && adoptedGroup.value ? adoptedGroup.value.memberIds : selectedStudentIds.value
  const selected = new Set(ids)
  const diagnosis = source.diagnosis
  if ('response_mode' in diagnosis) return { ...diagnosis, scope: { mode: 'selected', student_ids: [...ids] },
    students: diagnosis.students.filter(student => selected.has(student.student_id)) }
  return { ...diagnosis, scope: { mode: 'selected', student_ids: [...ids] },
    students: diagnosis.students.filter(student => selected.has(student.student_id)) }
})
const panelStudentIds = computed(() => selectedStudentIds.value)
const visibleStudentIds = ref<string[]>([])
const rangeBasisIds = computed(() => selectedStudentIds.value.length ? selectedStudentIds.value : visibleStudentIds.value)
const rangeBasisSelected = computed(() => selectedStudentIds.value.length > 0)
const selectedStudents = computed(() => {
  const selected = new Set(selectedStudentIds.value)
  return (training.diagnosis?.students ?? [])
    .filter(student => selected.has(student.student_id))
    .sort((a, b) => a.class_id.localeCompare(b.class_id, 'zh-CN', { numeric: true })
      || a.student_code.localeCompare(b.student_code, 'zh-CN', { numeric: true }))
    .map(student => ({ id: student.student_id, name: student.student_name }))
})
const previousStudents = ref<string[] | null>(null)
function changeStudents(ids: string[]) {
  previousStudents.value = adoptedGroup.value ? null : selectedStudentIds.value
  selectedStudentIds.value = ids
}
function undoStudents() {
  if (previousStudents.value && previousRange.value?.students === previousStudents.value) {
    undoRange()
    return
  }
  if (previousStudents.value) selectedStudentIds.value = previousStudents.value
  previousStudents.value = null
}
watch([() => training.diagnosis, purpose, trainingMode], () => { previousStudents.value = null })
function removeSelectedStudent(id: string) { changeStudents(selectedStudentIds.value.filter(item => item !== id)) }
const paperSummary = computed(() => {
  const n = paperStudentCount.value
  const paperLabel = purpose.value === 'handout' ? '讲义' : '训练卷'
  return paperMode.value === 'individual'
    ? `${n} 名学生 · 各 1 份${paperLabel} · 每份 ≤${questionCount.value} 题 · 难度 ≤${difficultyMax.value} 级`
    : `${n} 名学生共用 1 份${paperLabel} · ≤${questionCount.value} 题 · 难度 ≤${difficultyMax.value} 级`
})
const classes = computed(() => [...new Set(students.value.map(student => student.class_name).filter((name): name is string => Boolean(name)))].sort((a,b) => a.localeCompare(b, 'zh-CN', { numeric: true })))
const selectedClass = computed(() => training.studentScope.mode === 'class' ? training.studentScope.classIds[0] || training.studentScope.classId : '')
const studentTiers = computed(() => new Map<string, StandingTier>((mastery.overview?.students ?? []).flatMap(student => {
  const tier = student.standing?.semester?.tier
  return tier ? [[student.student_id, tier] as const] : []
})))
const wrongBookScopeKeys = computed(() => individualScope.value.fullVolume ? [] : individualScope.value.keys)
async function setScopeClass(name: string) {
  await applyEvidenceScope(semesterEvidenceQuery({ mode: name ? 'class' : 'all', class_ids: name ? [name] : [], score_rate_min: training.studentScope.scoreRateMin, score_rate_max: training.studentScope.scoreRateMax }, curriculumScope.selectedVolumeId))
}
async function setScoreRange(min: number | null, max: number | null) {
  await applyEvidenceScope(semesterEvidenceQuery({ mode: selectedClass.value ? 'class' : 'all', class_ids: selectedClass.value ? [selectedClass.value] : [], score_rate_min: min, score_rate_max: max }, curriculumScope.selectedVolumeId))
}
const paperNumericSettingsValid = computed(() => (
  validPaperQuestionCount(purpose.value, questionCount.value)
  && Number.isInteger(maxQuestionsPerSkill.value) && maxQuestionsPerSkill.value >= (purpose.value === 'handout' ? 1 : 0) && maxQuestionsPerSkill.value <= questionCount.value
  && Number.isInteger(maxWrittenQuestions.value) && maxWrittenQuestions.value >= 0 && maxWrittenQuestions.value <= questionCount.value
  && Number.isInteger(recentActivityCount.value) && recentActivityCount.value >= 0
  && Number.isSafeInteger(recentHandoutDays.value) && recentHandoutDays.value >= 0
  && (paperMode.value !== 'individual' || [maxUnmeasuredQuestions.value, maxConsolidationQuestions.value].every(value => value === null || (Number.isInteger(value) && value >= 0 && value <= questionCount.value)))
  && Number.isInteger(difficultyMax.value)
  && difficultyMax.value >= 1
  && difficultyMax.value <= 10
))
// 多人同一套卷用成员需求并集出题；一人一卷用章/节范围出题。
// 出卷页按最后编辑页记录的模式（paperMode）取对应的校验。
const sharedSettingsValid = computed(() => (
  Boolean(training.diagnosis)
  && (adoptedGroup.value ? adoptedGroup.value.memberIds.length > 0 : selectedStudentIds.value.length > 0)
  && (adoptedGroup.value ? selectedTargetKeys.value.length > 0 : individualScope.value.keys.length > 0)
  && paperNumericSettingsValid.value
  && (!adoptedGroup.value || adoptedGroup.value.memberIds.length >= 2)
))
const individualSettingsValid = computed(() => (
  Boolean(training.diagnosis)
  && selectedStudentIds.value.length > 0
  && individualScope.value.keys.length > 0
  && paperNumericSettingsValid.value
))
const paperSettingsValid = computed(() => (
  paperMode.value === 'shared'
    ? sharedSettingsValid.value
    : individualSettingsValid.value
))
const expectedPaperCount = computed(() => paperMode.value === 'shared' ? 1 : paperStudentCount.value)

const sourceStudentScope = computed<TrainingStudentScopeRequest>(() => ({
  mode: training.studentScope.mode,
  student_ids: [...training.studentScope.studentIds],
  ...(training.studentScope.classId ? { class_id: training.studentScope.classId } : {}),
  ...(training.studentScope.classIds.length ? { class_ids: [...training.studentScope.classIds] } : {}),
  score_rate_min: training.studentScope.scoreRateMin,
  score_rate_max: training.studentScope.scoreRateMax,
  include_student_ids: [...training.studentScope.includeStudentIds],
  exclude_student_ids: [...training.studentScope.excludeStudentIds],
  use_historical_fallback: training.studentScope.useHistoricalFallback,
}))
const personalizedScope = computed<TrainingStudentScopeRequest>(() => ({ mode: 'selected',
  student_ids: [...(paperMode.value === 'shared' && adoptedGroup.value ? adoptedGroup.value.memberIds : selectedStudentIds.value)], use_historical_fallback: false }))
const chapterGroupBlockedReason = computed(() => {
  if (!adoptedGroup.value) return ''
  if (training.analysisState === 'loading') return '正在更新学生范围，请稍候。'
  const allowed = new Set(training.diagnosis?.students.map(student => student.student_id) ?? [])
  return adoptedGroup.value.memberIds.some(id => !allowed.has(id))
    ? '来源范围已变化，所采用小组含范围外学生。请恢复原范围或调整勾选名单。' : ''
})
const panelValid = computed(() => panelStudentIds.value.length > 0 && Boolean(curriculumScope.selectedVolumeId)
  && individualScope.value.keys.length > 0
  && (purpose.value === 'wrong_book' || (paperSettingsValid.value && !chapterGroupBlockedReason.value))
  && training.analysisState !== 'loading')
const blockedReason = computed(() => !panelStudentIds.value.length ? '请先勾选学生'
  : !individualScope.value.keys.length ? '请勾选训练范围'
  : chapterGroupBlockedReason.value || (!paperNumericSettingsValid.value ? '请检查题数与各项上限' : '正在更新学生范围，请稍候。'))
const personalizedExamScope = computed<TrainingExamScopeRequest>(() => ({
  mode: 'semester',
  session_ids: [],
  curriculum_volume_id: curriculumScope.selectedVolumeId ?? '',
}))
const paperSourceKey = computed(() => JSON.stringify({ scope: sourceStudentScope.value, exam_scope: personalizedExamScope.value }))
async function loadPaperDiagnosis(force = false): Promise<void> {
  if (trainingMode.value !== 'paper' || !training.hasCurrentDiagnosis) return
  const basis = training.diagnosis
  if (!basis) return
  const key = paperSourceKey.value
  const previous = paperSource.value
  const keepPrevious = previous.kind === 'ready' && previous.key === key && previous.basis === basis
  if (!force && keepPrevious && !previous.pending) return
  paperSourceController?.abort()
  const controller = new AbortController()
  paperSourceController = controller
  if (!keepPrevious) paperSource.value = { kind: 'loading', key }
  paperSourceReading.value = true
  paperSourceError.value = false
  try {
    let pending = false
    const diagnosis = await trainingApi.diagnosePaper({ scope: sourceStudentScope.value, exam_scope: personalizedExamScope.value }, controller.signal,
      marked => { pending = marked })
    if (controller.signal.aborted || key !== paperSourceKey.value || basis !== training.diagnosis || !training.hasCurrentDiagnosis) return
    paperSource.value = { kind: 'ready', key, basis, diagnosis, pending }
  } catch {
    if (controller.signal.aborted || key !== paperSourceKey.value) return
    paperSourceError.value = true
    if (!keepPrevious) paperSource.value = { kind: 'error', key }
  } finally {
    if (paperSourceController === controller) {
      paperSourceController = null
      paperSourceReading.value = false
    }
  }
}
const groupingSettings = computed<TrainingGroupingRequest>(() => ({
  scope_keys: [...individualScope.value.keys],
  ...sourceFilters.value,
  question_count: questionCount.value,
  purpose: purpose.value === 'wrong_book' ? 'training' : purpose.value, max_questions_per_skill: maxQuestionsPerSkill.value || 1,
  max_written_questions: maxWrittenQuestions.value, recent_activity_count: recentActivityCount.value,
  difficulty_max: difficultyMax.value,
  exclude_current_exam_originals: excludeCurrentOriginals.value, curriculum_volume_id: curriculumScope.selectedVolumeId ?? '',
  teaching_progress_chapter_id: teachingProgressChapterId.value,
}))
const activeEvidenceQuery = computed<GraphQueryInput | null>(() => {
  return semesterEvidenceQuery({
      mode: training.studentScope.mode,
      ...(training.studentScope.classId ? { class_id: training.studentScope.classId } : {}),
      ...(training.studentScope.classIds.length ? { class_ids: [...training.studentScope.classIds] } : {}),
      ...(training.studentScope.studentIds.length ? { student_ids: [...training.studentScope.studentIds] } : {}),
      score_rate_min: training.studentScope.scoreRateMin,
      score_rate_max: training.studentScope.scoreRateMax,
      include_student_ids: [...training.studentScope.includeStudentIds],
      exclude_student_ids: [...training.studentScope.excludeStudentIds],
      use_historical_fallback: training.studentScope.useHistoricalFallback,
    }, curriculumScope.selectedVolumeId)
})

async function analyze(): Promise<void> {
  try {
    await training.analyze()
  } catch {
    // The store publishes a safe user-facing recovery message.
  }
}

function refreshTrainingData(): void {
  if (sourceReading.value) return
  if (training.publicationPending) void analyze()
  else void loadPaperDiagnosis(true)
}

useSemesterPublication(
  () => publicationPending.value ? curriculumScope.selectedVolumeId : null,
  () => sourceReading.value || groupChecking.value,
  refreshTrainingData,
)

async function applyEvidenceScope(query: GraphQueryInput): Promise<void> {
  query = semesterEvidenceQuery(query.scope, curriculumScope.selectedVolumeId)
  chapterScope.value = query
  saveEvidenceScope(query)
  training.setStudentScope({
    mode: query.scope.mode,
    studentIds: [...(query.scope.student_ids ?? [])],
    classId: query.scope.class_id ?? '',
    classIds: [...(query.scope.class_ids ?? (query.scope.class_id ? [query.scope.class_id] : []))],
    scoreRateMin: query.scope.score_rate_min ?? null,
    scoreRateMax: query.scope.score_rate_max ?? null,
    includeStudentIds: [...(query.scope.include_student_ids ?? [])],
    excludeStudentIds: [...(query.scope.exclude_student_ids ?? [])],
    useHistoricalFallback: query.scope.use_historical_fallback !== false,
  })
  training.setExamScope({
    mode: 'semester', sessionIds: [], curriculumVolumeId: curriculumScope.selectedVolumeId ?? '',
  })
  if (!training.hasCurrentDiagnosis && training.analysisState !== 'loading') await analyze()
}

async function generatePaperDraft(): Promise<void> {
  if (groupChecking.value || publicationPending.value || sourceReading.value) return
  groupMessage.value = ''
  if (!paperDiagnosis.value) return
  if (paperMode.value === 'shared' && adoptedGroup.value) {
    groupChecking.value = true
    const key = paperSourceKey.value
    const basis = training.diagnosis
    const selectionKey = JSON.stringify([adoptedGroup.value.memberIds, adoptedGroup.value.targetKeys, adoptedGroup.value.scopeKeys])
    try {
      let pending = false
      const response = await trainingApi.diagnose({ scope: sourceStudentScope.value, exam_scope: personalizedExamScope.value,
        grouping: { ...groupingSettings.value, scope_keys: adoptedGroup.value.scopeKeys,
          member_ids: adoptedGroup.value.memberIds, target_keys: adoptedGroup.value.targetKeys } }, undefined,
      marked => { pending = marked })
      if (key !== paperSourceKey.value || basis !== training.diagnosis || !adoptedGroup.value
        || selectionKey !== JSON.stringify([adoptedGroup.value.memberIds, adoptedGroup.value.targetKeys, adoptedGroup.value.scopeKeys])) {
        groupMessage.value = '来源范围已变化，已保留当前成员与出卷设置，请重新核对。'
        return
      }
      if (pending) {
        if (paperSource.value.kind === 'ready') paperSource.value = { ...paperSource.value, pending }
        return
      }
      const checked = response.grouping?.selection
      if (!checked?.ready) {
        groupMessage.value = checked?.issues.join('；') || '当前小组需要重新核对，请回到出训练调整。'
        return
      }
      if (!training.diagnosis) return
      paperSource.value = { kind: 'ready', key: paperSourceKey.value, basis: training.diagnosis, diagnosis: response, pending: false }
      await nextTick()
    } catch {
      groupMessage.value = '小组依据暂时无法核对，已保留成员与出卷设置，请重试。'
      return
    } finally { groupChecking.value = false }
  }
  await paperDraft.value?.generate()
}

function clearGroupAdoption(): void {
  adoptedGroup.value = null
  groupEditor.value = null
  selectedTargetKeys.value = []
  groupMessage.value = '名单或范围已改变，按普通出卷处理。'
}

// 上游页（按章节/按学生训练）完成设置后跳转到出卷页：
// 以最后编辑的页为准记录出卷模式。
function goPaper(mode: 'individual' | 'shared'): void {
  if (purpose.value === 'wrong_book' || !panelValid.value) return
  paperMode.value = mode
  groupMessage.value = ''
  void router.push({ name: 'training', query: { mode: 'paper', fresh: '1' } })
}

const freshDraftRequested = computed(() => route.query.fresh === '1')
let freshDraftTriggered = false
watch([freshDraftRequested, paperDiagnosis, paperSettingsValid, draftRequestState, paperDraft, groupChecking, publicationPending, sourceReading], () => {
  if (!freshDraftRequested.value || freshDraftTriggered || !paperDraft.value || !paperDiagnosis.value || !paperSettingsValid.value || draftRequestState.value === 'loading' || groupChecking.value || publicationPending.value || sourceReading.value) return
  freshDraftTriggered = true
  void (async () => {
    await nextTick()
    await generatePaperDraft()
    const query = { ...route.query }
    delete query.fresh
    await router.replace({ query })
    freshDraftTriggered = false
  })()
}, { immediate: true, flush: 'post' })

const paperBackTarget = computed(() => ({ name: 'training', query: { mode: 'setup' } }))
function onDraftDismissed() {
  groupMessage.value = '已放弃草稿，当前勾选和出卷设置已保留。'
  void router.replace(paperBackTarget.value)
}

function onPaperStageChange(stage: 'diagnosis' | 'draft' | 'wps' | 'scan'): void {
  workflowStage.value = stage
  if (stage !== 'diagnosis' && adoptedGroup.value && !arrangements.value.some(group => group.groupId === adoptedGroup.value?.groupId)) {
    arrangements.value = [...arrangements.value, { ...adoptedGroup.value }]
  }
}

async function loadStudents(): Promise<void> {
  studentsController?.abort()
  const controller = new AbortController()
  studentsController = controller
  referenceState.value = 'loading'
  try {
    students.value = await fetchStudents(controller.signal)
    if (controller.signal.aborted) return
    referenceState.value = 'ready'
    if (curriculumScope.loadState === 'ready') {
      const generalQuery = loadEvidenceScope()
      const savedQuery = generalQuery ?? chapterScope.value
      let scope = savedQuery?.scope ?? { mode: 'all' as const }
      if (scope.mode === 'selected' || scope.mode === 'student') {
        const ids = scope.student_ids ?? []
        selectedStudentIds.value = [...ids]
        const names = new Set(students.value.filter(student => ids.includes(String(student.id))).map(student => student.class_name).filter(Boolean))
        const name = names.size === 1 ? [...names][0] : null
        scope = name ? { mode: 'class', class_ids: [name] } : { mode: 'all' }
      }
      await applyEvidenceScope(semesterEvidenceQuery(scope, curriculumScope.selectedVolumeId))
    }
  } catch {
    if (controller.signal.aborted) return
    students.value = []
    referenceState.value = 'error'
  } finally {
    if (studentsController === controller) studentsController = null
  }
}

watch(() => training.diagnosis, (diagnosis) => {
  // 诊断尚未就绪时不做清理：暂存的勾选要等到知识目录到达后再校验，
  // 否则会在目录为空时被误清空，导致草稿指纹对不上。
  if (!diagnosis) return
  const validStudents = new Set(diagnosis.students.map(student => student.student_id))
  const nextStudents = selectedStudentIds.value.filter(id => validStudents.has(id))
  if (nextStudents.length !== selectedStudentIds.value.length) selectedStudentIds.value = nextStudents
  const validKeys = new Set([...(diagnosis.knowledge_catalog ?? []).map(item => item.knowledge_key),
    ...(curriculumScope.selectedVolume?.chapters ?? []).flatMap(chapter => [chapter.knowledge_id, ...chapter.sections.map(section => section.knowledge_id)])])
  // filter 总是返回新数组；内容没变就不赋值，避免触发下游草稿重置。
  const nextTargets = selectedTargetKeys.value.filter((key) => validKeys.has(key))
  if (nextTargets.length !== selectedTargetKeys.value.length || nextTargets.some((key, index) => key !== selectedTargetKeys.value[index])) {
    selectedTargetKeys.value = nextTargets
  }
  const nextRanges = selectedRangeKeys.value.filter((key) => validKeys.has(key))
  if (nextRanges.length !== selectedRangeKeys.value.length || nextRanges.some((key, index) => key !== selectedRangeKeys.value[index])) {
    selectedRangeKeys.value = nextRanges
  }
}, { immediate: true })

const previousRange = ref<{ keys: string[]; targets: string[]; students?: string[] } | null>(null)
function focusType({ key, sectionKey, studentIds }: { key: string; sectionKey: string; studentIds: string[] }) {
  if (purpose.value === 'wrong_book' || !studentIds.length) return
  if (selectedTargetKeys.value.length === 1 && selectedTargetKeys.value[0] === key
    && selectedStudentIds.value.length === studentIds.length && studentIds.every(id => selectedStudentIds.value.includes(id))) return
  previousStudents.value = [...selectedStudentIds.value]
  previousRange.value = {
    keys: [...selectedRangeKeys.value], targets: [...selectedTargetKeys.value], students: previousStudents.value,
  }
  adoptedGroup.value = null
  groupEditor.value = null
  selectedStudentIds.value = [...studentIds]
  selectedRangeKeys.value = [sectionKey]
  selectedTargetKeys.value = [key]
  rangeInitialized.value = true
  scopeMode.value = 'focused'
}

watch([() => curriculumScope.selectedVolumeId, () => training.diagnosis, trainingMode, purpose, teachingProgressChapterId], () => {
  previousRange.value = null
})
function undoRange() {
  if (!previousRange.value) return
  if (previousRange.value.students && previousRange.value.students === previousStudents.value) {
    selectedStudentIds.value = previousRange.value.students
    previousStudents.value = null
  }
  selectedRangeKeys.value = previousRange.value.keys
  selectedTargetKeys.value = previousRange.value.targets
  previousRange.value = null
}
function setTrainingRanges(keys: string[]) {
  previousRange.value = adoptedGroup.value ? null : { keys: [...selectedRangeKeys.value], targets: [...selectedTargetKeys.value] }
  selectedTargetKeys.value = []
  selectedRangeKeys.value = [...keys]
  rangeInitialized.value = true
  scopeMode.value = 'focused'
}
watch([() => curriculumScope.selectedVolume, () => training.diagnosis], ([volume, diagnosis]) => {
  if (rangeInitialized.value || !volume || !diagnosis) return
  const legacyKey = sectionKey.value || chapterKey.value
  const legacyRange = adoptedGroup.value?.scopeKeys
    ?? (legacyGroupScope && purpose.value !== 'wrong_book' && legacyKey
      && selectedPracticeRange(volume, [legacyKey]).keys.length ? [legacyKey] : null)
  const inferred = resolvePaperScope(volume, selectedStudentIds.value.length ? selectionDiagnosis.value : diagnosis,
    selectedRangeKeys.value, teachingProgressChapterId.value, 'comprehensive')
  selectedRangeKeys.value = legacyRange ?? (purpose.value === 'wrong_book'
    ? volume.chapters.map(chapter => chapter.knowledge_id) : [...inferred.keys])
  scopeMode.value = 'focused'
  rangeInitialized.value = true
}, { immediate: true })
watch([selectedStudentIds, selectedRangeKeys, paperMode, paperSourceKey], (_next, previous) => {
  const group = adoptedGroup.value
  if (!group) return
  const same = (left: string[], right: string[]) => JSON.stringify([...new Set(left)].sort()) === JSON.stringify([...new Set(right)].sort())
  if (paperMode.value === 'individual' || !same(selectedStudentIds.value, group.memberIds)
    || !same(individualScope.value.keys, selectedPracticeRange(curriculumScope.selectedVolume, group.scopeKeys).keys)
    || (previous && previous[3] !== paperSourceKey.value)) clearGroupAdoption()
})

function currentRules(): PracticeRules { return { questionCount: questionCount.value, difficultyMax: difficultyMax.value,
  maxQuestionsPerSkill: maxQuestionsPerSkill.value, maxWrittenQuestions: maxWrittenQuestions.value,
  recentActivityCount: recentActivityCount.value, recentHandoutDays: recentHandoutDays.value,
  maxConsolidationQuestions: maxConsolidationQuestions.value, maxUnmeasuredQuestions: maxUnmeasuredQuestions.value,
  lossStepMatching: lossStepMatching.value, sourceFilters: sourceFilters.value } }
watch(purpose, (next, previous) => {
  if (previous === 'training') trainingRules.value = currentRules()
  if (previous === 'handout') handoutRules.value = currentRules()
  if (next === 'wrong_book') return
  const rules = next === 'handout' ? handoutRules.value : trainingRules.value
  questionCount.value = rules.questionCount; difficultyMax.value = rules.difficultyMax
  maxQuestionsPerSkill.value = rules.maxQuestionsPerSkill; maxWrittenQuestions.value = rules.maxWrittenQuestions
  recentActivityCount.value = rules.recentActivityCount; maxConsolidationQuestions.value = rules.maxConsolidationQuestions
  recentHandoutDays.value = rules.recentHandoutDays
  maxUnmeasuredQuestions.value = rules.maxUnmeasuredQuestions
  lossStepMatching.value = rules.lossStepMatching
  sourceFilters.value = rules.sourceFilters ?? EMPTY_SOURCE_FILTERS
}, { flush: 'sync' })
watch([questionCount, difficultyMax, maxQuestionsPerSkill, maxWrittenQuestions, recentActivityCount, recentHandoutDays, maxConsolidationQuestions, maxUnmeasuredQuestions, lossStepMatching, sourceFilters], () => {
  if (purpose.value === 'training') trainingRules.value = currentRules()
  if (purpose.value === 'handout') handoutRules.value = currentRules()
})
watch(selectedTargetKeys, keys => {
  if (adoptedGroup.value && JSON.stringify([...keys].sort()) !== JSON.stringify([...adoptedGroup.value.targetKeys].sort())) {
    clearGroupAdoption()
  }
})

watch(
  [
    selectedTargetKeys,
    selectedRangeKeys,
    questionCount, purpose, maxQuestionsPerSkill, maxWrittenQuestions, recentActivityCount, recentHandoutDays, selectedStudentIds,
    maxConsolidationQuestions, maxUnmeasuredQuestions, wrongBookSessionIds, wrongBookJobId, wrongBookFormat, includeSourceLabel, includeAnswerSpace, filterCurrentNeeds,
    difficultyMax, lossStepMatching, sourceFilters,
    teachingProgressChapterId,
    scopeMode,
    excludeCurrentOriginals,
    paperMode,
    chapterKey, sectionKey, chapterScope, groupSort, groupEditor, adoptedGroup, arrangements,
  ],
  () => {
    savePaperSelectionSession({
      rangeSelectionVersion: rangeInitialized.value ? 1 : undefined,
      targetKeys: [...selectedTargetKeys.value],
      rangeKeys: [...selectedRangeKeys.value],
      questionCount: questionCount.value,
      purpose: purpose.value, selectedStudentIds: [...selectedStudentIds.value], trainingRules: { ...trainingRules.value }, handoutRules: { ...handoutRules.value },
      wrongBook: { sessionIds: wrongBookSessionIds.value, jobId: wrongBookJobId.value, format: wrongBookFormat.value, includeSourceLabel: includeSourceLabel.value, includeAnswerSpace: includeAnswerSpace.value, filterCurrentNeeds: filterCurrentNeeds.value }, maxQuestionsPerSkill: maxQuestionsPerSkill.value,
      maxWrittenQuestions: maxWrittenQuestions.value, recentActivityCount: recentActivityCount.value,
      recentHandoutDays: recentHandoutDays.value,
      difficultyMax: difficultyMax.value,
      teachingProgressChapterId: teachingProgressChapterId.value,
      scopeMode: scopeMode.value,
      excludeCurrentOriginals: excludeCurrentOriginals.value,
      paperMode: paperMode.value,
      chapterKey: chapterKey.value, sectionKey: sectionKey.value, chapterScope: chapterScope.value,
      groupSort: groupSort.value,
      groupEditor: groupEditor.value, adoptedGroup: adoptedGroup.value, arrangements: arrangements.value,
    })
  },
)

watch(() => route.query.wrong_book_job, value => {
  const id = typeof value === 'string' ? Number(value) : NaN
  if (!Number.isSafeInteger(id) || id <= 0) return
  wrongBookJobId.value = id
  purpose.value = 'wrong_book'
}, { immediate: true })
watch(wrongBookJobId, id => {
  if (id === null && route.query.wrong_book_job === undefined) return
  if (id !== null && route.query.wrong_book_job === String(id)) return
  const query = { ...route.query }
  if (id === null) delete query.wrong_book_job
  else query.wrong_book_job = String(id)
  void router.replace({ query })
})

watch([trainingMode, () => training.diagnosis, paperSourceKey], () => {
  paperSourceController?.abort()
  if (paperSource.value.kind !== 'idle' && paperSource.value.key !== paperSourceKey.value) paperSource.value = { kind: 'idle' }
  if (trainingMode.value === 'paper' && training.hasCurrentDiagnosis) void loadPaperDiagnosis()
}, { immediate: true })

// 后台写入会使诊断适用范围失效（diagnosis 还在但不再算“当前”），
// 页面仍显示旧结果时重新分析一次，下面的 watcher 再按新诊断重拉来源。
watch(() => training.hasCurrentDiagnosis, (current, previous) => {
  if (current || !previous || referenceState.value !== 'ready'
    || training.diagnosis === null || training.analysisState === 'loading') return
  void analyze()
})

watch(() => curriculumScope.selectedVolumeId, (_next, previous) => {
  if (initialVolumePending && previous === null) { initialVolumePending = false; return }
  adoptedGroup.value = null
  groupEditor.value = null
  chapterKey.value = curriculumScope.selectedVolume?.chapters[0]?.knowledge_id ?? ''
  sectionKey.value = ''
  selectedTargetKeys.value = []
  selectedRangeKeys.value = []
  rangeInitialized.value = false
  if (referenceState.value === 'ready' && activeEvidenceQuery.value) void applyEvidenceScope(activeEvidenceQuery.value)
})
watch(() => curriculumScope.loadState, state => {
  if (state === 'ready' && referenceState.value === 'ready' && training.analysisState === 'idle' && activeEvidenceQuery.value) {
    void applyEvidenceScope(activeEvidenceQuery.value)
  }
})
watch([() => curriculumScope.selectedVolumeId, selectedClass, trainingMode], ([volumeId, className, mode]) => {
  if (!volumeId || mode === 'paper') return
  mastery.scopeSelection = className || 'all'
  void mastery.load(volumeId, false, false)
}, { immediate: true })

onMounted(() => void loadStudents())
onBeforeUnmount(() => { studentsController?.abort(); paperSourceController?.abort(); training.stopReading(); mastery.stopReading() })
</script>

<template>
  <section ref="workspace" class="training-workspace knowledge-training-page" :class="{ 'is-setup': trainingMode !== 'paper' }" :style="{ '--training-page-header-height': `${pageHeaderHeight}px` }" aria-labelledby="training-title">
    <PageHeader :title="trainingPageTitle" title-id="training-title" class="knowledge-training-header" :class="{ 'training-draft-header': draftOpen }">
      <template v-if="draftOpen || openingDraft" #back><BackButton :label="draftBack.label" :to="draftBack.to" /></template>
      <template #meta>
        <span v-if="draftOpen && draftContext" class="page-header__text"><template v-if="draftWorkspace?.current === 'review'">{{ draftContext.purpose === 'handout' ? '讲义' : '训练卷' }} · </template>{{ draftContext.mode === 'individual' ? '一人一卷' : '多人同卷' }} · {{ draftContext.studentCount }} 名学生 · 每卷 {{ draftContext.questionCount }} 题 · 难度 ≤ {{ draftContext.difficultyMax }} 级<template v-if="draftWorkspace"> · 草稿版本 V{{ draftWorkspace.revision }}</template></span>
        <template v-else-if="curriculumScope.selectedVolume && training.diagnosis">
          <template v-if="trainingMode !== 'paper'">
            <span>{{ training.diagnosis.exam_scope.sessions?.length ?? 0 }} 场考试 + 已发布训练</span>
            <span>{{ selectedClass ? classLabel(selectedClass) + ' · ' : '' }}{{ selectedStudentCount }} 名学生</span>
            <AppHelpTooltip v-if="training.diagnosis.warnings.length" :label="`数据说明（${training.diagnosis.warnings.length}）`"><ul><li v-for="warning in training.diagnosis.warnings" :key="warning">{{ warning }}</li></ul></AppHelpTooltip>
          </template>
          <span v-else>{{ paperStudentCount }} 名学生</span>
        </template>
      </template>
      <template v-if="!draftOpen" #navigation><KnowledgeTrainingTabs /></template>
      <template v-if="draftOpen && draftWorkspace" #actions><StepProgress :steps="draftWorkspace.steps" :current="draftWorkspace.current" aria-label="草稿步骤" @select="paperDraft?.selectWorkspaceStep($event)" /></template>
      <template #feedback>
        <FeedbackBanner
          v-if="referenceState === 'error' && trainingMode === 'paper'"
          tone="error"
          title="学生名单读取失败，已保留筛选条件。" action-label="重新读取名单" @action="loadStudents"
        />
        <FeedbackBanner v-if="training.errorMessage" tone="error" :title="training.errorMessage" action-label="重试诊断" @action="analyze" />
        <FeedbackBanner v-if="groupMessage" tone="info" :title="groupMessage" />
        <FeedbackBanner v-if="publicationPending && !training.errorMessage" tone="info"
          :description="sourceReading ? '正在读取学情，当前显示上次结果。' : '当前显示上次结果。发布后会更新，也可以手动更新。'"
          :action-label="sourceReading ? undefined : '更新学情'" @action="refreshTrainingData" />
      </template>
    </PageHeader>

    <section v-if="trainingMode !== 'paper'" class="practice-workspace">
      <SemesterPrompt v-if="!curriculumScope.selectedVolumeId" />
      <StatePanel v-else-if="referenceState === 'loading'" kind="loading" title="正在读取学生名单…" />
      <div v-else-if="referenceState === 'ready'" class="practice-layout">
        <StudentPicker :model-value="selectedStudentIds" :can-undo="!!previousStudents" @update:model-value="changeStudents" @undo="undoStudents"
          :diagnosis="training.diagnosis" :load-failed="training.analysisState === 'error'" :roster="students" :classes="classes" :tiers="studentTiers"
          :selected-class="selectedClass" :score-min="training.studentScope.scoreRateMin" :score-max="training.studentScope.scoreRateMax"
          @show-student="showStudent" @select-class="setScopeClass" @score-range="setScoreRange" @filtered="visibleStudentIds = $event">
          <template #mode>
            <p v-if="adoptedGroup" class="training-adopted-group">已采用 {{ adoptedGroup.memberIds.length }} 人小组，按共同目标出卷。改变名单、范围或改为一人一卷后按普通出卷处理。</p>
          </template>
        </StudentPicker>
        <PaperSettingsPanel :student-ids="panelStudentIds" :selected-students="selectedStudents" :summary="paperSummary"
          :volume-id="curriculumScope.selectedVolumeId ?? ''" :scope-keys="wrongBookScopeKeys" :valid="panelValid" :blocked-reason="blockedReason"
          :generating="draftRequestState === 'loading'" :target-kind="paperDiagnosis?.target_kind ?? training.diagnosis?.target_kind" v-model:purpose="purpose" v-model:paper-mode="paperMode"
          v-model:question-count="questionCount" v-model:difficulty-max="difficultyMax" v-model:max-questions-per-skill="maxQuestionsPerSkill"
          v-model:max-written-questions="maxWrittenQuestions" v-model:recent-activity-count="recentActivityCount"
          v-model:recent-handout-days="recentHandoutDays" v-model:source-filters="sourceFilters"
          v-model:max-consolidation-questions="maxConsolidationQuestions" v-model:max-unmeasured-questions="maxUnmeasuredQuestions"
          v-model:loss-step-matching="lossStepMatching"
          v-model:wrong-book-session-ids="wrongBookSessionIds" v-model:wrong-book-job-id="wrongBookJobId" v-model:wrong-book-format="wrongBookFormat" v-model:include-source-label="includeSourceLabel" v-model:include-answer-space="includeAnswerSpace" v-model:filter-current-needs="filterCurrentNeeds"
          @go-paper="goPaper(paperMode)" @remove-student="removeSelectedStudent">
          <template #range>
            <label v-if="purpose !== 'wrong_book' && curriculumScope.selectedVolume" class="paper-caption">
              已学到
              <TSelect v-select-input v-model="teachingProgressChapterId" class="app-select" aria-label="已学到" placeholder="按考试记录判断">
                <TOption value="" label="按考试记录判断" />
                <TOption v-for="chapter in curriculumScope.selectedVolume.chapters" :key="chapter.id" :value="chapter.id" :label="chapter.label" />
              </TSelect>
            </label>
            <KnowledgeRangeList v-if="training.diagnosis" :volume="curriculumScope.selectedVolume" :diagnosis="training.diagnosis"
              :student-ids="rangeBasisIds" :basis-selected="rangeBasisSelected" :purpose="purpose" :progress-id="learnedScope.progressId" :learned-keys="learnedScope.keys"
              :target-names="targetNames" :target-label="targetLabel" :range-keys="selectedRangeKeys" :can-undo="!!previousRange"
              :locked-target-key="selectedTargetKeys.length === 1 ? selectedTargetKeys[0] : ''" @focus-type="focusType"
              @update:range-keys="setTrainingRanges" @clear-target="setTrainingRanges(selectedRangeKeys)" @undo="undoRange" />
            <StatePanel v-else-if="training.analysisState === 'error'" compact kind="error" title="训练范围暂时无法读取" retry-label="重试诊断" @retry="analyze" />
            <StatePanel v-else compact kind="loading" title="正在汇总学生与知识点…" />
          </template>
        </PaperSettingsPanel>
      </div>
      <StatePanel v-else kind="error" title="学生名单读取失败，已保留筛选条件。" retry-label="重新读取名单" @retry="loadStudents" />
      <StudentQuickView v-if="training.diagnosis" v-model:open="quickOpen" :student="quickStudent" :diagnosis="training.diagnosis" @wrong-book="chooseWrongBook" />
    </section>

    <section v-else class="paper-workspace">

      <StatePanel v-if="!training.diagnosis && typeof route.query.draft !== 'string' && (referenceState === 'loading' || sourceReading)"
        kind="loading" title="正在读取出卷依据…" />
      <StatePanel v-else-if="!training.diagnosis && typeof route.query.draft !== 'string'"
        kind="empty" title="请先勾选学生和训练范围">
        <template #actions><AppButton variant="secondary" @click="router.push(paperBackTarget)">返回出训练</AppButton></template>
      </StatePanel>
      <template v-else>
        <StatePanel v-if="paperSource.kind === 'loading'" kind="loading" compact title="正在读取完整出卷依据…" />
        <FeedbackBanner v-if="paperSourceError" tone="error" title="完整出卷依据暂时无法读取，已保留成员与出卷设置；已有草稿仍可恢复。" />
        <AppButton v-if="paperSource.kind === 'error'" @click="loadPaperDiagnosis()">重新加载出卷依据</AppButton>
        <div class="paper-console is-reviewing">
          <div class="paper-console__main">
            <div v-if="!draftOpen && !openingDraft" class="paper-review-bar">
              <strong>{{ (draftContext?.mode ?? paperMode) === 'individual' ? '一人一卷' : '多人同卷' }}</strong>
              <span v-if="(draftContext?.mode ?? paperMode) === 'shared'">供 <b>{{ draftContext?.studentCount ?? paperStudentCount }}</b> 名学生共同练习</span>
              <span v-else>{{ draftContext?.studentCount ?? paperStudentCount }} 名学生</span>
              <span>每卷 {{ draftContext?.questionCount ?? questionCount }} 题 · 难度 ≤ {{ draftContext?.difficultyMax ?? difficultyMax }} 级</span>
              <span>{{ (draftContext?.purpose ?? purpose) === 'handout' ? '讲义 · 只打印' : '训练卷 · 可回收' }}</span>
              <AppHelpTooltip v-if="!draftContext" class="paper-settings-summary" label="选题细则"><p>同{{ targetLabel }}{{ maxQuestionsPerSkill ? '最多 ' + maxQuestionsPerSkill + ' 道' : paperMode === 'shared' ? '最多 1 道' : '按失分数自动安排 1–3 道' }} · 解答题最多 {{ maxWrittenQuestions }} 道</p><p>{{ recentActivityCount === 0 ? '不排除近期原题' : purpose === 'handout' ? `排除最近 ${recentActivityCount} 次已批改考试原题 · 可复用历史训练题` : `排除最近 ${recentActivityCount} 次已批改考试与训练原题` }}</p></AppHelpTooltip>
              <RouterLink class="paper-review-bar__back" :to="paperBackTarget">调整出卷设置</RouterLink>
              <AppButton v-if="workflowStage === 'diagnosis'" variant="primary" data-testid="generate-paper-draft"
                :disabled="!paperSettingsValid || !paperDiagnosis || publicationPending || sourceReading"
                :loading="groupChecking || draftRequestState === 'loading'"
                :loading-label="groupChecking ? '正在核对小组' : '正在生成并核对草稿'"
                :title="publicationPending ? '请先更新学情' : undefined" @click="generatePaperDraft">生成 {{ expectedPaperCount }} 份草稿</AppButton>
            </div>
            <p v-if="!openingDraft && workflowStage === 'diagnosis' && !paperSettingsValid" class="paper-review-hint">
              {{ paperMode === 'shared'
                ? '多人同卷：请回到训练页选择学生和章节范围，或采用一个小组。'
                : '一人一卷：请回到“出训练”勾选学生和章／节范围。' }}
            </p>

            <PersonalizedRecommendationDraft
              ref="paperDraft"
              :initial-draft-id="typeof route.query.draft === 'string' ? route.query.draft : undefined"
              :initial-focus="returnFocus"
              :initial-step="route.query.step === 'review' || route.query.step === 'print' ? route.query.step : undefined"
              :skip-restore="freshDraftRequested"
              external-setup
              :diagnosis="paperDiagnosis"
              :scope="personalizedScope"
              :exam-scope="personalizedExamScope"
              :purpose="purpose === 'wrong_book' ? 'training' : purpose"
              :max-consolidation-questions="maxConsolidationQuestions"
              :max-unmeasured-questions="maxUnmeasuredQuestions"
              :loss-step-matching="lossStepMatching"
              :max-questions-per-skill="maxQuestionsPerSkill"
              :max-written-questions="maxWrittenQuestions"
              :recent-activity-count="recentActivityCount"
              :recent-handout-days="recentHandoutDays"
              :source-filters="sourceFilters"
              :question-count="questionCount"
              :difficulty-max="difficultyMax"
              :teaching-progress-chapter-id="teachingProgressChapterId"

              :exclude-current-exam-originals="excludeCurrentOriginals"
              :paper-mode="paperMode"
              :target-keys="selectedTargetKeys"
              :scope-keys="paperMode === 'shared' && adoptedGroup ? [] : individualScope.keys"
              :group-scope-keys="paperMode === 'shared' ? adoptedGroup?.scopeKeys : undefined"
              :curriculum-volume-id="curriculumScope.selectedVolumeId"
              :disabled="!paperSettingsValid || !paperDiagnosis || publicationPending || sourceReading"
              @context-change="draftContext = $event"
              @workspace-change="draftWorkspace = $event"
              @focus-consumed="consumeReturnFocus"
              @discarded="onDraftDismissed"
              @stage-change="onPaperStageChange"
              @state-change="draftRequestState = $event"
            />
          </div>
        </div>
      </template>
    </section>
  </section>
</template>

<style scoped>
.training-workspace{grid-template-columns:minmax(0,1fr);min-width:0}
.training-heading--compact{display:flex;align-items:center;justify-content:space-between;gap:var(--space-4);padding:0;border:0;min-height:0}
.training-heading h1{font-size:var(--font-size-h1);margin:0}
.training-page-summary{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:var(--space-3);color:var(--color-text-muted);font-size:var(--font-size-dense)}
.training-scope-filters{margin-top:0}
.training-scope-filters :deep(.evidence-scope__quickbar){gap:var(--space-3);padding:var(--space-3) var(--space-4)}
.training-scope-filters :deep(.evidence-scope__snapshot-text){flex-direction:column;gap:2px;border-left-width:2px;padding-block:0}
.training-scope-filters :deep(.evidence-scope__snapshot-text strong){font-size:var(--font-size-caption);font-weight:var(--font-weight-medium)}
.training-scope-filters :deep(.evidence-scope__quickbar>label){flex-basis:112px;min-width:112px}
.training-mode-panel,.paper-workspace{min-width:0;background:var(--color-bg-surface);border:1px solid var(--color-border-default);border-radius:var(--radius-panel);overflow:clip;box-shadow:var(--shadow-raised)}
.training-mode-panel__heading{display:flex;justify-content:space-between;align-items:center;gap:var(--space-4);padding:var(--space-4) var(--space-5);border-bottom:1px solid var(--color-border-default)}
.training-mode-panel__heading h2{margin:0;font-size:var(--font-size-h3)}
.training-mode-panel__heading>span{color:var(--color-text-muted);font-size:var(--font-size-caption)}
.training-selection-layout{display:grid;grid-template-columns:minmax(0,1fr) 330px;align-items:start;gap:var(--space-4);padding:var(--space-4)}
.training-selection-layout>.paper-settings-panel{margin:0;position:sticky;top:var(--space-4)}
.training-selection-layout>.training-data-note,.training-selection-layout>.training-adopted-group{grid-column:1/-1}
.training-selection-layout>.training-data-note{grid-row:3;margin:0}
.training-selection-layout>.training-adopted-group{grid-row:4}
.training-selection-layout>.chapter-training,.training-selection-layout>.knowledge-structure{grid-column:1;grid-row:1/3;min-width:0}
.training-selection-layout>.paper-settings-panel{grid-column:2;grid-row:1/3}
.training-adopted-group{display:flex;justify-content:space-between;align-items:center;gap:var(--space-3);font-size:var(--font-size-dense);color:var(--color-text-secondary)}
.training-data-note{font-size:var(--font-size-caption);color:var(--color-text-muted)}
.training-updating{margin:0;padding:var(--space-2) var(--space-5);color:var(--color-text-muted);font-size:var(--font-size-caption)}
.paper-console{
  --draft-panel-height:max(430px, calc(100dvh - var(--training-page-header-height, var(--page-header-height)) - var(--page-inset-top) - var(--page-inset-bottom) - 2 * var(--space-5) - 2px));
  padding:var(--space-5);
  min-width:0
}
.paper-console__main{min-width:0;display:grid;gap:var(--space-3)}
.paper-review-bar{display:flex;flex-wrap:wrap;align-items:center;gap:var(--space-2) var(--space-4);padding-bottom:var(--space-3);font-size:var(--font-size-dense);border-bottom:1px solid var(--color-border-subtle)}
.paper-review-bar>span{color:var(--color-text-secondary)}
.paper-review-bar__back{margin-left:auto;color:var(--color-accent);font-size:var(--font-size-dense);text-decoration:none}
.paper-review-hint{margin:0;font-size:var(--font-size-dense);color:var(--color-warning)}
.training-workspace :deep(.training-draft-header){gap:var(--space-3)}
.training-workspace :deep(.training-draft-header .page-header__lead){flex:1}
@media(max-width:900px){.training-workspace :deep(.training-draft-header .page-header__actions){width:100%;margin-inline-start:0;justify-content:flex-start}}
@media(max-width:760px){.training-workspace :deep(.training-draft-header .step-progress__connector){flex-basis:10px;margin-inline:var(--space-1)}}

.training-workspace :deep(.knowledge-training-tabs>span){display:none}
@media(max-width:1100px){.training-selection-layout{grid-template-columns:minmax(0,1fr)}.training-selection-layout>.paper-settings-panel{position:static;grid-column:1;grid-row:auto}.training-selection-layout>.chapter-training,.training-selection-layout>.knowledge-structure{grid-row:auto}.training-selection-layout>.training-data-note,.training-selection-layout>.training-adopted-group{grid-row:auto}}
@media(max-width:760px){.training-workspace{gap:var(--space-3)}.training-heading--compact{flex-wrap:wrap}.training-mode-panel__heading{padding:var(--space-3);flex-wrap:wrap}.training-selection-layout{padding:var(--space-3)}.paper-console{padding:var(--space-3)}.training-adopted-group{flex-wrap:wrap}.paper-review-bar__back{margin-left:0}}
</style>
