<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useResizeObserver } from '@vueuse/core'

import { fetchGraphEvidence, type GraphEvidenceItem, type GraphQueryInput } from '../api/graph'
import { formatScore } from '../lib/format'
import { STEP_STATE_LABELS, STEP_SOURCE_LABELS } from '../api/step-diagnosis'
import QuestionHtmlBlock from '../components/question-bank/QuestionHtmlBlock.vue'
import {
  knowledgeLeafLabel,
  questionBankApi,
  type QuestionBankDetail,
  type QuestionBankTagType,
} from '../api/question-bank'
import {
  fetchStudentExamResults,
  type StudentExamResultItem,
  type StudentExamResultSession,
  type StudentSummary,
} from '../api/students'
import AppButton from '../components/design-system/AppButton.vue'
import AppDialog from '../components/design-system/AppDialog.vue'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../components/ui/sheet'
import BackButton from '../components/design-system/BackButton.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import StudentKeyStepRepeatsCard from '../components/students/StudentKeyStepRepeatsCard.vue'
import { presetWrongQuestionBook } from '../features/training/paper-selection-session'
import QuestionContentRenderer from '../components/question-bank/QuestionContentRenderer.vue'
import { loadEvidenceScope, semesterEvidenceQuery } from '../features/evidence-scope/session'
import { useSessionStore } from '../stores/session'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useEvidenceViewer, type ViewerPoint } from '../composables/use-evidence-viewer'

interface KnowledgeRow {
  key: string
  sessionId: number
  studentId: number
  studentName: string
  studentCode: string
  questionId: string
  bankQuestionId: number | null
  scoreAwarded: number
  fullScore: number
  reason: string
  evidenceUrl: string
  assessment: string
}

interface KnowledgeSessionGroup {
  sessionId: number
  sessionName: string
  items: KnowledgeRow[]
}

interface QuestionGroup {
  questionId: string
  bankQuestionId: number | null
  rows: KnowledgeRow[]
}

interface QuestionSessionGroup {
  sessionId: number
  sessionName: string
  questions: QuestionGroup[]
}

const route = useRoute()
const router = useRouter()
const sessionStore = useSessionStore()
const curriculumScope = useCurriculumScopeStore()

const studentId = computed(() => String(route.params.studentId ?? ''))
const knowledgeKey = computed(() => typeof route.query.knowledge === 'string'
  ? route.query.knowledge.trim()
  : '')
const knowledgeLabel = computed(() => typeof route.query.klabel === 'string'
  ? route.query.klabel
  : '')
const groupMode = computed(() => route.query.mode === 'questions' && knowledgeKey.value !== '')
const knowledgeMode = computed(() => knowledgeKey.value !== '' && !groupMode.value)
const groupTitle = computed(() => knowledgeLeafLabel(knowledgeLabel.value)
  .replace(/^(?:题型|技能)[·：:]\s*/, '').trim() || '群体错题')
const groupLocation = computed(() => knowledgeLabel.value.split(/[|｜/]/)
  .slice(0, -1).map(part => part.trim()).filter(Boolean).join(' · '))
const backTarget = computed(() => (
  route.query.from === 'overview'
    ? { name: 'knowledge-overview' }
    : {
      name: 'training',
      query: { mode: 'setup' },
    }
))
const backDestination = computed(() => {
  if (route.query.from === 'overview') return '学情'
  return '出训练'
})

const student = ref<StudentSummary | null>(null)
const sessions = ref<StudentExamResultSession[]>([])
const totalSessions = ref(0)
const page = ref(1)
const totalPages = ref(0)
const EVIDENCE_PAGE_SIZE = 10
const onlyDeducted = ref(true)
const keyStepJumpMessage = ref('')
function openWrongBook() {
  if (!student.value) return
  presetWrongQuestionBook({ studentId: String(student.value.id), classId: student.value.class_name })
  void router.push({ name: 'training', query: { mode: 'setup' } })
}
const loadState = ref<'loading' | 'ready' | 'error'>('loading')
const loadingMore = ref(false)
const preview = ref<{ url: string; label: string } | null>(null)
const previewViewer = useEvidenceViewer()
const previewCanvas = ref<HTMLElement | null>(null)
const previewDragging = ref(false)
const previewKey = computed(() => `${preview.value?.url ?? ''}:${previewViewer.imageKey.value}`)
let previewLoad = { key: '', generation: 0 }
let previewPointerId: number | null = null
let previewPointer: ViewerPoint = { x: 0, y: 0 }
const knowledgeSessions = ref<KnowledgeSessionGroup[]>([])
const questionSessions = ref<QuestionSessionGroup[]>([])
const knowledgeStudentName = ref('')
const groupStudentCount = ref(0)
const expandedQuestions = ref<string[]>([])
let controller: AbortController | null = null

function formatDate(value: string | null): string {
  if (!value) return '—'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleDateString('zh-CN')
}

function sessionDate(session: StudentExamResultSession): string {
  return formatDate(session.graded_at ?? session.exam_created_at)
}

function reasonText(item: StudentExamResultItem): string {
  return item.deduction_reason || item.error_summary || '—'
}

async function scrollToKeyStepItem(payload: {
  sessionId: number
  questionId: string
  key: string
  stepId: string
  page: number | null
}): Promise<void> {
  keyStepJumpMessage.value = ''
  const findRow = () => document.querySelector<HTMLElement>(
    `[data-key-step-qref="${payload.sessionId}|${CSS.escape(payload.questionId)}"]`,
  )
  let row = findRow()
  while (!row && payload.page !== null && page.value < payload.page) {
    const previousPage = page.value
    await load(page.value + 1)
    if (page.value === previousPage) break
    await nextTick()
    row = findRow()
  }
  if (!row) {
    keyStepJumpMessage.value = payload.page === null
      ? '暂时无法确定该小问所在页码，请展开全部作答后重试。'
      : `该小问在第 ${payload.page} 页；已尝试加载，当前列表中未找到对应题行。`
    return
  }
  row.scrollIntoView({ block: 'center', behavior: 'smooth' })
  row.classList.add('is-key-step-flash')
  const step = row.querySelector<HTMLElement>(`[data-key-step-keys~="${CSS.escape(payload.key)}"]`)
    ?? row.querySelector<HTMLElement>(`[data-key-step-id="${CSS.escape(payload.stepId)}"]`)
  step?.classList.add('is-key-step-flash')
  window.setTimeout(() => {
    row.classList.remove('is-key-step-flash')
    step?.classList.remove('is-key-step-flash')
  }, 2600)
}

async function load(nextPage: number): Promise<void> {
  controller?.abort()
  const active = new AbortController()
  controller = active
  if (nextPage === 1) loadState.value = 'loading'
  else loadingMore.value = true
  try {
    const response = await fetchStudentExamResults(studentId.value, {
      onlyDeducted: onlyDeducted.value,
      page: nextPage,
      pageSize: EVIDENCE_PAGE_SIZE,
      curriculumVolumeId: curriculumScope.selectedVolumeId ?? '',
    }, active.signal)
    student.value = response.student
    sessions.value = nextPage === 1 ? response.sessions : [...sessions.value, ...response.sessions]
    totalSessions.value = response.total_sessions
    page.value = response.page
    totalPages.value = response.total_pages
    loadState.value = 'ready'
  } catch {
    if (active.signal.aborted) return
    if (nextPage === 1) loadState.value = 'error'
  } finally {
    if (controller === active) controller = null
    loadingMore.value = false
  }
}

// 场次排序：按考试列表的创建时间由新到旧，列表外的场次数值大的（通常是新的）排前。
function sessionOrderIndex(): Map<number, number> {
  const order = new Map<number, number>()
  ;[...sessionStore.sessions]
    .sort((left, right) => (right.created_at ?? '').localeCompare(left.created_at ?? ''))
    .forEach((session, index) => order.set(session.id, index))
  return order
}

function toRow(item: GraphEvidenceItem): KnowledgeRow {
  return {
    key: `${item.session_id}:${item.student_id}:${item.question_id}`,
    sessionId: item.session_id,
    studentId: item.student_id,
    studentName: item.student_name,
    studentCode: item.student_code,
    questionId: item.question_id,
    bankQuestionId: item.bank_question_id ?? null,
    scoreAwarded: item.score_awarded,
    fullScore: item.full_score,
    reason: item.deduction_reason ?? '',
    evidenceUrl: item.evidence_url ?? '',
    assessment: item.assessment?.reason === 'blank_or_no_valid_work'
      ? '空白或无有效作答：未据此判定具体知识失败'
      : item.assessment?.reason === 'assessment_needs_review'
        ? '作答待核查：暂不计入掌握度'
      : item.assessment?.granularity === 'part'
      ? `小问综合表现，内部归因有限 · 难度 ${item.assessment.part_difficulty ?? '尚未细分'}${item.assessment.part_difficulty == null ? '' : '/10（估计）'}`
      : '整题标签关联，细点归属尚未整理',
  }
}

function sortSessions<T extends { sessionId: number }>(groups: T[]): T[] {
  const order = sessionOrderIndex()
  return groups.sort((left, right) => {
    const leftIndex = order.get(left.sessionId)
    const rightIndex = order.get(right.sessionId)
    if (leftIndex !== undefined || rightIndex !== undefined) {
      return (leftIndex ?? Number.MAX_SAFE_INTEGER) - (rightIndex ?? Number.MAX_SAFE_INTEGER)
    }
    return right.sessionId - left.sessionId
  })
}

async function loadKnowledgeEvidence(): Promise<void> {
  controller?.abort()
  const active = new AbortController()
  controller = active
  loadState.value = 'loading'
  try {
    const saved = loadEvidenceScope()
    const query: GraphQueryInput = semesterEvidenceQuery(groupMode.value
        ? (saved?.scope ?? { mode: 'all' })
        : { mode: 'selected', student_ids: [studentId.value] }, curriculumScope.selectedVolumeId)
    const first = await fetchGraphEvidence(query, knowledgeKey.value, active.signal, 1)
    const items = [...first.items]
    for (let nextPage = 2; nextPage <= first.total_pages; nextPage += 1) {
      const response = await fetchGraphEvidence(query, knowledgeKey.value, active.signal, nextPage)
      items.push(...response.items)
    }
    // 只保留答错项。
    const wrong = items.filter((item) => item.score_awarded < item.full_score).map(toRow)
    if (groupMode.value) {
      groupStudentCount.value = new Set(wrong.map((row) => row.studentId)).size
      const bySessionMap = new Map<number, QuestionSessionGroup>()
      for (const row of wrong) {
        let group = bySessionMap.get(row.sessionId)
        if (!group) {
          group = { sessionId: row.sessionId, sessionName: '', questions: [] }
          bySessionMap.set(row.sessionId, group)
        }
        let question = group.questions.find((entry) => entry.questionId === row.questionId)
        if (!question) {
          question = { questionId: row.questionId, bankQuestionId: row.bankQuestionId, rows: [] }
          group.questions.push(question)
        }
        question.rows.push(row)
      }
      const names = new Map(items.map((item) => [item.session_id, item.session_name]))
      for (const group of bySessionMap.values()) {
        group.sessionName = names.get(group.sessionId) ?? `考试 ${group.sessionId}`
      }
      questionSessions.value = sortSessions([...bySessionMap.values()])
      knowledgeSessions.value = []
    } else {
      knowledgeStudentName.value = wrong[0]?.studentName ?? ''
      const bySessionMap = new Map<number, KnowledgeSessionGroup>()
      for (const row of wrong) {
        const group = bySessionMap.get(row.sessionId)
        if (group) group.items.push(row)
        else bySessionMap.set(row.sessionId, { sessionId: row.sessionId, sessionName: '', items: [row] })
      }
      const names = new Map(items.map((item) => [item.session_id, item.session_name]))
      for (const group of bySessionMap.values()) {
        group.sessionName = names.get(group.sessionId) ?? `考试 ${group.sessionId}`
      }
      knowledgeSessions.value = sortSessions([...bySessionMap.values()])
      questionSessions.value = []
    }
    loadState.value = 'ready'
  } catch {
    if (active.signal.aborted) return
    loadState.value = 'error'
  } finally {
    if (controller === active) controller = null
  }
}

function toggleDeducted(next: boolean): void {
  if (onlyDeducted.value === next) return
  onlyDeducted.value = next
  keyStepJumpMessage.value = ''
  void load(1)
}

function loadMore(): void {
  if (loadingMore.value || page.value >= totalPages.value) return
  void load(page.value + 1)
}

function retry(): void {
  if (knowledgeMode.value || groupMode.value) void loadKnowledgeEvidence()
  else void load(1)
}

function toggleQuestion(key: string): void {
  expandedQuestions.value = expandedQuestions.value.includes(key)
    ? expandedQuestions.value.filter((item) => item !== key)
    : [...expandedQuestions.value, key]
}

function openPreview(url: string, label: string): void {
  preview.value = { url, label }
  previewViewer.resetForRecord(url)
}

function closePreview(): void {
  stopPreviewDragging()
  preview.value = null
}

watch(previewKey, (key) => {
  previewLoad = { key, generation: previewViewer.beginImageLoad() }
}, { flush: 'sync' })
useResizeObserver(previewCanvas, ([entry]) => {
  if (entry) previewViewer.setCanvasSize({ width: entry.contentRect.width, height: entry.contentRect.height })
})

function onPreviewLoad(event: Event): void {
  if (!(event.currentTarget instanceof HTMLImageElement)) return
  const image = event.currentTarget
  if (image.dataset.loadKey !== previewLoad.key) return
  previewViewer.acceptImage(previewLoad.generation, { width: image.naturalWidth, height: image.naturalHeight })
}

function onPreviewError(event: Event): void {
  if (!(event.currentTarget instanceof HTMLImageElement)) return
  if (event.currentTarget.dataset.loadKey === previewLoad.key) previewViewer.failImage(previewLoad.generation)
}

function onPreviewPointerDown(event: PointerEvent): void {
  if (event.button !== 0 || !(event.currentTarget instanceof HTMLElement)) return
  if (event.target instanceof Element && event.target.closest('button')) return
  previewPointerId = event.pointerId
  previewPointer = { x: event.clientX, y: event.clientY }
  previewDragging.value = true
  event.currentTarget.setPointerCapture?.(event.pointerId)
}

function onPreviewPointerMove(event: PointerEvent): void {
  if (!previewDragging.value || previewPointerId !== event.pointerId) return
  previewViewer.panBy({ x: event.clientX - previewPointer.x, y: event.clientY - previewPointer.y })
  previewPointer = { x: event.clientX, y: event.clientY }
}

function stopPreviewDragging(event?: PointerEvent): void {
  if (event && event.pointerId !== previewPointerId) return
  const canvas = previewCanvas.value
  const pointerId = previewPointerId
  previewPointerId = null
  previewDragging.value = false
  if (canvas && pointerId !== null && canvas.hasPointerCapture?.(pointerId)) canvas.releasePointerCapture?.(pointerId)
}

function onPreviewKeydown(event: KeyboardEvent): void {
  if (event.target !== event.currentTarget) return
  const deltas: Record<string, ViewerPoint> = {
    ArrowLeft: { x: -32, y: 0 }, ArrowRight: { x: 32, y: 0 },
    ArrowUp: { x: 0, y: -32 }, ArrowDown: { x: 0, y: 32 },
  }
  const delta = deltas[event.key]
  if (!delta) return
  event.preventDefault()
  previewViewer.panBy(delta)
}

// 「原题」右侧面板：复用题库详情接口与富文本渲染，只读展示，不跳路由。
const questionPanelId = ref<number | null>(null)
const questionPanelState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const questionPanelDetail = ref<QuestionBankDetail | null>(null)
let questionPanelController: AbortController | null = null

// 面板标签只展示可中文解释的维度；内部编码维度（curriculum_section、canonical_knowledge_id
// 等原始编码）与无法中文解读的值一律不显示。
interface QuestionPanelTagView {
  value: string
  display: string
}

interface QuestionPanelTagGroupView {
  key: string
  label: string
  tone: string
  tags: QuestionPanelTagView[]
}

const questionPanelTagGroupDefs: { type: QuestionBankTagType; label: string; tone: string }[] = [
  { type: 'knowledge_point', label: '知识点', tone: 'accent' },
  { type: 'method', label: '解题方法', tone: 'info' },
  { type: 'thought', label: '数学思想', tone: 'success' },
  { type: 'ability', label: '能力', tone: 'warning' },
  { type: 'model', label: '模型', tone: 'purple' },
  { type: 'special_type', label: '特殊题型/考法', tone: 'orange' },
  { type: 'error_type', label: '错误类型', tone: 'danger' },
  { type: 'exam_scope', label: '教材章节/考试范围', tone: 'teal' },
  { type: 'prerequisite', label: '前置知识', tone: 'accent' },
  { type: 'teaching_stage', label: '教学阶段', tone: 'purple' },
]

// 纯 ASCII 机器编码（如 bnu24-math-g7-lower-c04-s03）不适合直接展示，视为无法识别。
function isReadableTagValue(value: string): boolean {
  return /[一-鿿]/.test(value)
}

const questionPanelTagGroups = computed<QuestionPanelTagGroupView[]>(() => {
  const detail = questionPanelDetail.value
  if (!detail) return []
  return questionPanelTagGroupDefs
    .map((def) => ({
      key: def.type,
      label: def.label,
      tone: def.tone,
      tags: detail.tags
        .filter((tag) => tag.tag_type === def.type)
        .map((tag) => ({
          value: tag.tag_value,
          display: def.type === 'knowledge_point' ? knowledgeLeafLabel(tag.tag_value) : tag.tag_value,
        }))
        .filter((tag) => isReadableTagValue(tag.display)),
    }))
    .filter((group) => group.tags.length > 0)
})

// 页码取值 document 表示整份文档而非具体页码，按未记录处理。
function pageRangeText(value: string | null): string {
  return value && value !== 'document' ? value : '未记录'
}

async function openQuestionPanel(bankQuestionId: number): Promise<void> {
  questionPanelController?.abort()
  const active = new AbortController()
  questionPanelController = active
  questionPanelId.value = bankQuestionId
  questionPanelDetail.value = null
  questionPanelState.value = 'loading'
  try {
    const detail = await questionBankApi.getQuestion(bankQuestionId, active.signal)
    if (active.signal.aborted) return
    questionPanelDetail.value = detail
    questionPanelState.value = 'ready'
  } catch {
    if (active.signal.aborted) return
    questionPanelState.value = 'error'
  } finally {
    if (questionPanelController === active) questionPanelController = null
  }
}

function retryQuestionPanel(): void {
  if (questionPanelId.value !== null) void openQuestionPanel(questionPanelId.value)
}

function closeQuestionPanel(): void {
  questionPanelController?.abort()
  questionPanelController = null
  questionPanelId.value = null
  questionPanelDetail.value = null
  questionPanelState.value = 'idle'
}

function reloadSemester(): void {
  if (curriculumScope.loadState !== 'ready') return
  keyStepJumpMessage.value = ''
  sessions.value = []
  knowledgeSessions.value = []
  questionSessions.value = []
  if (knowledgeMode.value || groupMode.value) void loadKnowledgeEvidence()
  else void load(1)
}
watch([() => curriculumScope.loadState, () => curriculumScope.selectedVolumeId], reloadSemester)
onMounted(() => {
  reloadSemester()
})
onBeforeUnmount(() => {
  stopPreviewDragging()
  controller?.abort()
  questionPanelController?.abort()
})
</script>

<template>
  <section class="student-evidence" :class="{ 'student-evidence--group': groupMode }" aria-labelledby="student-evidence-title">
    <PageHeader
      :title="groupMode ? groupTitle : knowledgeMode ? (knowledgeStudentName || '学生作答证据') : (student ? student.name : '学生作答证据')"
      title-id="student-evidence-title"
    >
      <template #back><BackButton :to="backTarget" :label="backDestination" /></template>
      <template #meta>
        <template v-if="groupMode">
          <p v-if="groupLocation" class="student-evidence__meta-line">{{ groupLocation }}</p>
          <p class="student-evidence__meta-line">群体 {{ groupStudentCount }} 人答错 · 按考试与题目归类</p>
        </template>
        <p v-else-if="knowledgeMode" class="student-evidence__meta-line">{{ knowledgeLabel || knowledgeKey }} · 只看答错记录</p>
        <p v-else-if="student" class="student-evidence__meta-line">{{ student.student_code }} · {{ student.class_name || '未分班' }}</p>
      </template>
    </PageHeader>

    <div v-if="!knowledgeMode && !groupMode" class="student-evidence__toolbar">
      <div class="app-segmented" role="group" aria-label="作答范围">
        <button type="button" :class="{ 'is-active': onlyDeducted }" @click="toggleDeducted(true)">只看错题</button>
        <button type="button" :class="{ 'is-active': !onlyDeducted }" @click="toggleDeducted(false)">全部作答</button>
      </div>
      <AppButton :disabled="!student || !curriculumScope.selectedVolumeId" @click="openWrongBook">导出错题本</AppButton>
      <span v-if="loadState === 'ready'">共 {{ totalSessions }} 场考试</span>
    </div>


    <StatePanel v-if="loadState === 'loading'" kind="loading" title="正在读取学生的作答证据……" />
    <StatePanel
      v-else-if="loadState === 'error'"
      kind="error"
      title="作答证据暂时无法读取。请检查服务后重试。"
      retry-label="重新加载"
      @retry="retry"
    />

    <template v-else-if="groupMode">
      <StatePanel v-if="!questionSessions.length" kind="empty" title="当前群体在该知识点下没有答错记录。" />
      <article v-for="session in questionSessions" :key="session.sessionId" class="student-evidence__session">
        <header>
          <div><strong>{{ session.sessionName }}</strong></div>
          <b>{{ session.questions.length }} 道题</b>
        </header>
        <div v-for="question in session.questions" :key="question.questionId" class="student-evidence__question">
          <div class="student-evidence__question-bar">
            <button
              type="button"
              class="student-evidence__question-heading"
              :aria-expanded="expandedQuestions.includes(`${session.sessionId}:${question.questionId}`)"
              @click="toggleQuestion(`${session.sessionId}:${question.questionId}`)"
            >
              <strong>{{ question.questionId }}</strong>
              <span>{{ question.rows.length }} 人答错</span>
            </button>
            <button
              v-if="question.bankQuestionId"
              type="button"
              class="student-evidence__original"
              :aria-label="`查看 ${question.questionId} 的题库原题`"
              @click="openQuestionPanel(question.bankQuestionId)"
            >原题</button>
          </div>
          <ul v-if="expandedQuestions.includes(`${session.sessionId}:${question.questionId}`)">
            <li v-for="row in question.rows" :key="row.key">
              <span class="student-evidence__question-student"><b>{{ row.studentName }}</b><small>{{ row.studentCode }}</small></span>
              <span>{{ formatScore(row.scoreAwarded) }} / {{ formatScore(row.fullScore) }}</span>
              <span class="student-evidence__question-reason">{{ row.reason || '—' }}<br><small>{{ row.assessment }}</small></span>
              <button
                v-if="row.evidenceUrl"
                type="button"
                class="student-evidence__thumb"
                :aria-label="`放大查看 ${row.studentName} ${row.questionId} 的作答图像`"
                @click="openPreview(row.evidenceUrl, `${row.studentName} · ${row.questionId}`)"
              >
                <img :src="row.evidenceUrl" :alt="`${row.studentName} ${row.questionId} 作答图像`" loading="lazy">
              </button>
              <span v-else>—</span>
            </li>
          </ul>
        </div>
      </article>
    </template>

    <template v-else-if="knowledgeMode">
      <StatePanel v-if="!knowledgeSessions.length" kind="empty" title="该学生在该知识点下没有答错记录。" />
      <article v-for="session in knowledgeSessions" :key="session.sessionId" class="student-evidence__session">
        <header>
          <div><strong>{{ session.sessionName }}</strong></div>
          <b>{{ session.items.length }} 道错题</b>
        </header>
        <table class="app-table">
          <thead>
            <tr>
              <th scope="col">题号</th>
              <th scope="col" class="is-num">得分 / 满分</th>
              <th scope="col">扣分原因</th>
              <th scope="col">作答图像</th>
              <th scope="col">原题</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in session.items" :key="row.key">
              <td>{{ row.questionId }}</td>
              <td class="is-num">{{ formatScore(row.scoreAwarded) }} / {{ formatScore(row.fullScore) }}</td>
              <td>{{ row.reason || '—' }}<br><small>{{ row.assessment }}</small></td>
              <td>
                <button
                  v-if="row.evidenceUrl"
                  type="button"
                  class="student-evidence__thumb"
                  :aria-label="`放大查看 ${row.questionId} 的作答图像`"
                  @click="openPreview(row.evidenceUrl, `${row.studentName} · ${row.questionId}`)"
                >
                  <img :src="row.evidenceUrl" :alt="`${row.questionId} 作答图像`" loading="lazy">
                </button>
                <span v-else>—</span>
              </td>
              <td>
                <button
                  v-if="row.bankQuestionId"
                  type="button"
                  class="student-evidence__original"
                  :aria-label="`查看 ${row.questionId} 的题库原题`"
                  @click="openQuestionPanel(row.bankQuestionId)"
                >原题</button>
                <span v-else>—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </article>
    </template>

    <template v-else>
      <StudentKeyStepRepeatsCard
        :student-id="studentId"
        :curriculum-volume-id="curriculumScope.selectedVolumeId ?? ''"
        :only-deducted="onlyDeducted"
        :page-size="EVIDENCE_PAGE_SIZE"
        :jump-message="keyStepJumpMessage"
        @jump="scrollToKeyStepItem"
      />
      <StatePanel v-if="!sessions.length" kind="empty" title="该学生暂无考试作答记录。" />
      <template v-else>
        <article v-for="session in sessions" :key="session.session_id" class="student-evidence__session">
          <header>
            <div>
              <strong>{{ session.session_name }}</strong>
              <span>{{ sessionDate(session) }}</span>
            </div>
            <b>{{ formatScore(session.student_score) }} / {{ formatScore(session.total_score) }}</b>
          </header>
          <table class="app-table">
            <thead>
              <tr>
                <th scope="col">题号</th>
                <th scope="col" class="is-num">得分 / 满分</th>
                <th scope="col" class="is-num">扣分</th>
                <th scope="col">扣分原因</th>
                <th scope="col">作答图像</th>
                <th scope="col">原题</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="item in session.items"
                :key="item.detail_id"
                :data-key-step-qref="`${session.session_id}|${item.question_id}`"
              >
                <td>{{ item.question_id }}</td>
                <td class="is-num">{{ item.score_awarded === null ? '未单独给分' : formatScore(item.score_awarded) }} / {{ item.max_score === null ? '—' : formatScore(item.max_score) }}</td>
                <td class="is-num">{{ item.deduction_amount === null ? '—' : formatScore(item.deduction_amount) }}</td>
                <td>
                  {{ reasonText(item) }}
                  <div v-if="item.step_diagnosis" class="student-evidence__steps" data-testid="student-key-steps">
                    <template v-if="item.step_diagnosis.availability === 'available'">
                      <strong>卡在哪一步</strong><small>{{ STEP_SOURCE_LABELS[item.step_diagnosis.source] }}</small>
                      <div
                        v-for="step in item.step_diagnosis.steps.filter(entry => entry.state !== 'met')"
                        :key="step.step_id"
                        class="student-evidence__step"
                        :data-key-step-keys="step.key_steps.map(target => target.key).join(' ')"
                        :data-key-step-id="step.step_id"
                      >
                        <span>{{ STEP_STATE_LABELS[step.state] }} · {{ step.step_id }}</span>
                        <QuestionHtmlBlock :text="step.goal" inline typeset-text />
                        <small v-if="item.step_diagnosis.scope === 'key_steps'">{{ step.key_steps.map(target => target.name).join('、') || '未挂关键步骤' }}</small>
                        <p v-if="step.reason">阅卷说明：<QuestionHtmlBlock :text="step.reason" inline typeset-text /></p>
                      </div>
                      <p v-if="item.step_diagnosis.steps.some(step => step.state === 'met')">已完成：{{ item.step_diagnosis.steps.filter(step => step.state === 'met').map(step => step.step_id).join('、') }}</p>
                    </template>
                    <p v-else-if="item.step_diagnosis.availability === 'teacher_total_only'">缺少与教师最终分相符的步骤记录，暂不能定位失分步骤。</p>
                    <p v-else>未保存逐步记录，暂不能定位失分步骤。</p>
                  </div>
                </td>
                <td>
                  <button
                    v-if="item.evidence_url"
                    type="button"
                    class="student-evidence__thumb"
                    :aria-label="`放大查看 ${item.question_id} 的作答图像`"
                    @click="openPreview(item.evidence_url, `${student?.name ?? ''} · ${item.question_id}`)"
                  >
                    <img :src="item.evidence_url" :alt="`${item.question_id} 作答图像`" loading="lazy">
                  </button>
                  <span v-else>原卷已清理，分数和作答记录仍保留。</span>
                </td>
                <td>
                  <button
                    v-if="item.bank_question_id"
                    type="button"
                    class="student-evidence__original"
                    :aria-label="`查看 ${item.question_id} 的题库原题`"
                    @click="openQuestionPanel(item.bank_question_id)"
                  >原题</button>
                  <span v-else>—</span>
                </td>
              </tr>
            </tbody>
          </table>
        </article>
        <AppButton
          v-if="page < totalPages"
          block
          class="student-evidence__more"
          :loading="loadingMore"
          loading-label="正在加载"
          @click="loadMore"
        >
          加载更多（{{ page }} / {{ totalPages }} 页）
        </AppButton>
      </template>
    </template>

    <AppDialog :open="preview !== null" title="作答证据大图" class="student-evidence__preview" @update:open="(value: boolean) => { if (!value) closePreview() }">
      <template #header-extra><strong>{{ preview?.label }}</strong></template>
      <div v-if="preview" class="student-evidence__preview-viewer">
        <div class="student-evidence__preview-tools" role="toolbar" aria-label="作答证据图片查看工具">
          <AppButton variant="ghost" size="small" @click="previewViewer.fitWidth">适应宽度</AppButton>
          <AppButton variant="ghost" size="small" @click="previewViewer.setActualSize">原比例</AppButton>
          <AppButton variant="ghost" size="small" @click="previewViewer.zoomBy(-0.25)">缩小</AppButton>
          <output aria-label="当前缩放比例">{{ Math.round(previewViewer.scale.value * 100) }}%</output>
          <AppButton variant="ghost" size="small" @click="previewViewer.zoomBy(0.25)">放大</AppButton>
          <span>拖动或用方向键查看</span>
        </div>
        <div ref="previewCanvas" class="student-evidence__preview-canvas" :class="{ 'is-dragging': previewDragging }"
          tabindex="0" :aria-label="`${preview.label} 作答图片画布`" @keydown="onPreviewKeydown"
          @pointerdown="onPreviewPointerDown" @pointermove="onPreviewPointerMove"
          @pointerup="stopPreviewDragging" @pointercancel="stopPreviewDragging" @lostpointercapture="stopPreviewDragging">
          <img :key="previewKey" :src="preview.url" :data-load-key="previewKey" :alt="`${preview.label} 作答图像`"
            :style="{ transform: previewViewer.transform.value }" :class="{ 'is-unavailable': previewViewer.loadState.value === 'error' }"
            draggable="false" @load="onPreviewLoad" @error="onPreviewError">
          <p v-if="previewViewer.loadState.value === 'loading'" class="student-evidence__preview-state">正在读取图片…</p>
          <div v-else-if="previewViewer.loadState.value === 'error'" class="student-evidence__preview-state" role="alert">
            <p>作答图片暂时无法读取。</p>
            <AppButton variant="secondary" size="small" @click="previewViewer.retry">重新加载</AppButton>
          </div>
        </div>
      </div>
    </AppDialog>

    <Sheet :open="questionPanelState !== 'idle'" @update:open="(value: boolean) => { if (!value) closeQuestionPanel() }">
      <SheetContent class="question-panel" :aria-describedby="undefined">
          <SheetTitle v-if="questionPanelState !== 'ready' || !questionPanelDetail" class="n">题库原题</SheetTitle>
          <StatePanel
            v-if="questionPanelState === 'loading'"
            kind="loading"
            title="正在打开题库原题…"
          />
          <StatePanel
            v-else-if="questionPanelState === 'error'"
            kind="error"
            title="题库原题暂时无法读取"
            description="作答证据不受影响。"
            retry-label="重新加载"
            @retry="retryQuestionPanel"
          />
          <template v-else-if="questionPanelDetail">
            <SheetHeader class="question-panel__heading">
              <div>
                <SheetTitle as="h2" id="question-panel-title" tabindex="-1">
                  第 {{ questionPanelDetail.question_number || questionPanelDetail.id }} 题
                </SheetTitle>
                <p>{{ questionPanelDetail.paper_title || '未命名试卷' }}</p>
              </div>
            </SheetHeader>

            <dl class="question-panel__facts">
              <div><dt>题型</dt><dd>{{ questionPanelDetail.question_type || '未分类' }}</dd></div>
              <div><dt>难度</dt><dd>{{ questionPanelDetail.difficulty || '待定' }}</dd></div>
              <div><dt>页码</dt><dd>{{ pageRangeText(questionPanelDetail.page_range) }}</dd></div>
              <div><dt>图片</dt><dd>{{ questionPanelDetail.has_images ? '包含' : '无' }}</dd></div>
            </dl>

            <section class="question-panel__section">
              <h3>题干</h3>
              <QuestionContentRenderer
                :blocks="questionPanelDetail.rich_content.question_blocks"
                :fallback="questionPanelDetail.question_text"
                image-alt="题目配图"
                media-mode="detail"
              />
            </section>

            <details class="question-panel__section">
              <summary>答案与解析</summary>
              <QuestionContentRenderer
                :blocks="questionPanelDetail.rich_content.answer_blocks"
                :fallback="questionPanelDetail.answer_text"
                empty-label="暂未录入答案或解析"
                image-alt="答案配图"
                media-mode="detail"
              />
            </details>

            <section v-if="questionPanelDetail.previews.length" class="question-panel__section">
              <h3>原卷预览</h3>
              <div class="question-panel__previews">
                <template v-for="preview in questionPanelDetail.previews" :key="preview.preview_type">
                  <a v-if="preview.url" :href="preview.url" target="_blank" rel="noopener">
                    {{ preview.preview_type === 'question' ? '打开题目原卷' : '打开答案原卷' }}
                    <span v-if="preview.page_number"> · 第 {{ preview.page_number }} 页</span>
                  </a>
                  <span v-else>
                    {{ preview.preview_type === 'question' ? '题目原卷' : '答案原卷' }}暂不可用
                  </span>
                </template>
              </div>
            </section>

            <section v-if="questionPanelTagGroups.length" class="question-panel__section">
              <h3>标签</h3>
              <div class="question-panel__tag-groups">
                <section
                  v-for="group in questionPanelTagGroups"
                  :key="group.key"
                  class="question-panel__tag-group"
                  :data-tone="group.tone"
                >
                  <h4>{{ group.label }}</h4>
                  <ul>
                    <li
                      v-for="tag in group.tags"
                      :key="tag.value"
                      :title="tag.value === tag.display ? undefined : tag.value"
                    >{{ tag.display }}</li>
                  </ul>
                </section>
              </div>
            </section>
          </template>
      </SheetContent>
    </Sheet>
  </section>
</template>

<style scoped>
.student-evidence__steps { display: grid; gap: var(--space-2); margin-top: var(--space-2); padding: var(--space-3); border-radius: var(--radius-sm); background: var(--color-bg-subtle); }
.student-evidence__steps small { display: block; color: var(--color-text-muted); }
.student-evidence__steps p { margin: var(--space-1) 0; }
.student-evidence__step { padding-block: var(--space-1); }
.is-key-step-flash { background: var(--color-warning-subtle); outline: 1px solid var(--color-warning); }

.student-evidence { padding-block-end: var(--page-inset-bottom); }
.student-evidence > :not(.page-header):not(.page-header__sentinel) { margin-inline: var(--page-inset-x); }
.student-evidence__meta-line { margin: 0; }
.student-evidence--group :deep(.page-header__lead) {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: var(--space-1) var(--space-4);
  width: 100%;
}
.student-evidence--group :deep(.page-header__title) { grid-column: 2; }
.student-evidence--group :deep(.page-header__meta) {
  grid-column: 2;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--space-1);
}
@media (max-width: 600px) {
  .student-evidence--group :deep(.page-header__lead) { grid-template-columns: minmax(0, 1fr); gap: var(--space-2); }
  .student-evidence--group :deep(.page-header__title),
  .student-evidence--group :deep(.page-header__meta) { grid-column: 1; }
}
.student-evidence__toolbar { display: flex; justify-content: space-between; align-items: center; gap: var(--space-3); margin: var(--space-4) 0; }
.student-evidence__toolbar > span { color: var(--color-text-secondary); font-size: var(--font-size-dense); }



.student-evidence__session { margin-top: var(--space-4); border: 1px solid var(--color-border-default); border-radius: var(--radius-control); background: var(--color-bg-surface); overflow: hidden; }
.student-evidence__session > header { display: flex; justify-content: space-between; align-items: baseline; gap: var(--space-4); padding: var(--space-3) var(--space-4); border-bottom: 1px solid var(--color-border-default); background: var(--color-bg-subtle); }
.student-evidence__session > header span { margin-left: var(--space-2); color: var(--color-text-secondary); font-size: var(--font-size-dense); }
.student-evidence__session > header b { font-size: var(--font-size-h3); }
.student-evidence__question { border-bottom: 1px solid var(--color-border-default); }
.student-evidence__question:last-child { border-bottom: 0; }
.student-evidence__question-heading { display: flex; justify-content: space-between; align-items: center; gap: var(--space-3); width: 100%; padding: var(--space-2) var(--space-4); border: 0; background: transparent; color: var(--color-text-primary); cursor: pointer; }
.student-evidence__question-heading span { color: var(--color-text-secondary); font-size: var(--font-size-dense); }
.student-evidence__question ul { display: grid; gap: var(--space-2); margin: 0; padding: 0 var(--space-4) var(--space-3); list-style: none; }
.student-evidence__question li { display: grid; grid-template-columns: minmax(120px, 1fr) auto minmax(140px, 1.2fr) auto; align-items: center; gap: var(--space-3); }
.student-evidence__question-student { display: grid; line-height: 1.2; }
.student-evidence__question-student small { color: var(--color-text-muted); }
.student-evidence__question-reason { color: var(--color-text-secondary); }
.student-evidence__thumb { padding: 0; border: 1px solid var(--color-border-default); border-radius: calc(var(--radius) - 2px); background: var(--color-bg-subtle); cursor: zoom-in; }
.student-evidence__thumb img { display: block; width: clamp(112px, 16vw, 224px); height: 96px; object-fit: contain; }
.student-evidence__more { margin-bottom: var(--space-4); }
:global(.app-dialog.student-evidence__preview) { width: min(94vw, 1200px); height: min(88dvh, 900px); }
:global(.app-dialog.student-evidence__preview .app-dialog__body) { display: flex; min-height: 0; overflow: hidden; padding: 0; }
.student-evidence__preview-viewer { display: grid; flex: 1; min-width: 0; min-height: 0; grid-template-rows: auto minmax(0, 1fr); }
.student-evidence__preview-tools { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2); padding: var(--space-2) var(--space-3); background: var(--color-bg-surface); }
.student-evidence__preview-tools output, .student-evidence__preview-tools span { font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.student-evidence__preview-canvas { position: relative; min-height: 240px; overflow: hidden; background: var(--color-text-primary); cursor: grab; touch-action: none; user-select: none; }
.student-evidence__preview-canvas.is-dragging { cursor: grabbing; }
.student-evidence__preview-canvas > img { position: absolute; top: 50%; left: 50%; max-width: none; max-height: none; transform-origin: center; pointer-events: none; }
.student-evidence__preview-canvas > img.is-unavailable { visibility: hidden; }
.student-evidence__preview-state { position: absolute; inset: 0; display: grid; align-content: center; justify-items: center; gap: var(--space-2); margin: 0; color: var(--color-text-secondary); background: var(--color-bg-subtle); }
.student-evidence__question-bar { display: flex; align-items: center; gap: var(--space-2); padding-right: var(--space-3); }
.student-evidence__question-bar .student-evidence__question-heading { flex: 1; min-width: 0; }
.student-evidence__original { flex: none; padding: 3px 10px; border: 1px solid var(--color-border-default); border-radius: var(--radius-control); background: var(--color-bg-surface); color: var(--color-accent-active); font-size: var(--font-size-caption); cursor: pointer; }
.student-evidence__original:hover { border-color: var(--color-accent); background: var(--color-bg-selected); }
.question-panel { width: min(560px, 92vw); max-width: 100%; overflow-y: auto; padding: var(--space-5); gap: 0; }


.question-panel__heading { display: flex; justify-content: space-between; align-items: start; gap: var(--space-3); }
.question-panel__heading h2 { margin: 0 0 var(--space-1); font-size: var(--font-size-h3); font-weight: var(--font-weight-semibold); }
.question-panel__heading p { margin: 0; color: var(--color-text-secondary); font-size: var(--font-size-dense); }

.question-panel__facts { display: grid; grid-template-columns: repeat(2, 1fr); gap: var(--space-2) var(--space-4); margin: var(--space-4) 0; padding: var(--space-3); border: 1px solid var(--color-border-subtle); border-radius: var(--radius-control); background: var(--color-bg-subtle); }
.question-panel__facts div { display: flex; justify-content: space-between; gap: var(--space-3); }
.question-panel__facts dt { color: var(--color-text-muted); }
.question-panel__facts dd { margin: 0; }
.question-panel__section { margin-top: var(--space-4); }
.question-panel__section h3 { margin: 0 0 var(--space-2); }
.question-panel__section summary { cursor: pointer; font-weight: var(--font-weight-semibold); }
.question-panel__section summary + * { margin-top: var(--space-2); }
.question-panel__previews { display: grid; gap: var(--space-2); }
.question-panel__previews a { color: var(--color-accent-active); }
.question-panel__tag-groups { display: grid; gap: var(--space-3); }
.question-panel__tag-group h4 { margin: 0 0 var(--space-1); color: var(--color-text-secondary); font-size: var(--font-size-caption); font-weight: var(--font-weight-semibold); }
.question-panel__tag-group ul { display: flex; flex-wrap: wrap; gap: var(--space-2); margin: 0; padding: 0; list-style: none; }
.question-panel__tag-group li { padding: 3px 10px; border: 1px solid color-mix(in srgb, var(--qp-tag-tone) 32%, transparent); border-radius: 999px; background: var(--qp-tag-tint); color: var(--qp-tag-tone); font-size: var(--font-size-caption); }
.question-panel__tag-group[data-tone='accent'] { --qp-tag-tone: var(--color-accent); --qp-tag-tint: var(--color-accent-subtle); }
.question-panel__tag-group[data-tone='info'] { --qp-tag-tone: var(--color-info); --qp-tag-tint: var(--color-info-subtle); }
.question-panel__tag-group[data-tone='success'] { --qp-tag-tone: var(--color-success); --qp-tag-tint: var(--color-success-subtle); }
.question-panel__tag-group[data-tone='warning'] { --qp-tag-tone: var(--color-warning); --qp-tag-tint: var(--color-warning-subtle); }
.question-panel__tag-group[data-tone='danger'] { --qp-tag-tone: var(--color-danger); --qp-tag-tint: var(--color-danger-subtle); }
.question-panel__tag-group[data-tone='purple'] { --qp-tag-tone: color-mix(in srgb, var(--color-accent) 55%, var(--color-danger)); --qp-tag-tint: color-mix(in srgb, var(--color-accent-subtle) 55%, var(--color-danger-subtle)); }
.question-panel__tag-group[data-tone='orange'] { --qp-tag-tone: color-mix(in srgb, var(--color-warning) 55%, var(--color-danger)); --qp-tag-tint: color-mix(in srgb, var(--color-warning-subtle) 55%, var(--color-danger-subtle)); }
.question-panel__tag-group[data-tone='teal'] { --qp-tag-tone: color-mix(in srgb, var(--color-info) 55%, var(--color-success)); --qp-tag-tint: color-mix(in srgb, var(--color-info-subtle) 55%, var(--color-success-subtle)); }
</style>
