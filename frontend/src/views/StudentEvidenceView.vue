<script setup lang="ts">
import { Maximize2 } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { fetchGraphEvidence, type GraphEvidenceItem, type GraphQueryInput } from '../api/graph'
import { formatScore } from '../lib/format'
import { vContentChange } from '../lib/utils'
import { moveInList } from '../features/training/list-navigation'
import SemesterPrompt from '../components/knowledge-training/SemesterPrompt.vue'
import { knowledgeLeafLabel, questionBankApi, type QuestionBankDetail } from '../api/question-bank'
import AppButton from '../components/design-system/AppButton.vue'
import AppIconButton from '../components/design-system/AppIconButton.vue'
import BackButton from '../components/design-system/BackButton.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import QuestionAnswerPreview from '../components/question-bank/QuestionAnswerPreview.vue'
import QuestionContentRenderer from '../components/question-bank/QuestionContentRenderer.vue'
import BankQuestionSheet from '../components/students/BankQuestionSheet.vue'
import EvidencePreviewDialog from '../components/students/EvidencePreviewDialog.vue'
import { loadEvidenceScope, semesterEvidenceQuery } from '../features/evidence-scope/session'
import { useSemesterPublication } from '../features/evidence-scope/use-semester-publication'
import { useSessionStore } from '../stores/session'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'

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
const backDestination = computed(() => route.query.from === 'assembly' ? '班级组卷'
  : route.query.from === 'chapter-exam' ? '章节考情' : '学情')
const backTarget = computed(() => {
  const path = route.query.returnTo
  if (typeof path === 'string' && /^\/(?!\/)/.test(path) && !/[\\\r\n]/.test(path)) return path
  if (route.query.from === 'assembly') return '/question-assembly?mode=assistant'
  if (route.query.from === 'chapter-exam') return '/question-bank?tab=exam'
  return { name: 'knowledge-overview', query: { view: 'students' } }
})

const loadState = ref<'loading' | 'ready' | 'error'>('loading')
const publicationPending = ref(false)
const preview = ref<{ url: string; label: string } | null>(null)
const questionSessions = ref<QuestionSessionGroup[]>([])
const knowledgeStudentName = ref('')
const groupStudentCount = ref(0)
const evidenceSummary = computed(() => {
  if (!questionSessions.value.length) return groupMode.value ? groupTitle.value : knowledgeLabel.value
  const count = `${questionSessions.value.length} 场考试`
  return (groupMode.value
    ? [groupLocation.value, groupTitle.value, count, `${groupStudentCount.value} 人失分`]
    : [knowledgeStudentName.value, knowledgeLabel.value || knowledgeKey.value, count]
  ).filter(Boolean).join(' · ')
})
const selectedQuestionKey = ref('')
const selectedRowKey = ref('')
const evidenceTab = ref<'work' | 'original'>('work')
const roster = ref<HTMLElement | null>(null)
const lastStudent = new Map<string, { row: string; top: number }>()
const imageFailed = ref(false)
const questions = computed(() => questionSessions.value.flatMap(session => session.questions.map(question => ({
  ...question, sessionName: session.sessionName, key: `${session.sessionId}:${question.questionId}`,
}))))
const selectedQuestion = computed(() => questions.value.find(question => question.key === selectedQuestionKey.value)
  ?? questions.value[0] ?? null)
const selectedRow = computed(() => selectedQuestion.value?.rows.find(row => row.key === selectedRowKey.value)
  ?? selectedQuestion.value?.rows[0] ?? null)
const visibleBankQuestionId = computed(() => selectedRow.value?.bankQuestionId ?? selectedQuestion.value?.bankQuestionId ?? null)
const original = shallowRef<QuestionBankDetail | null>(null)
const originalLoad = ref<'loading' | 'ready' | 'error'>('loading')
const originalRetry = ref(0)
let controller: AbortController | null = null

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
    const key = knowledgeKey.value
    let pending = false
    const trackPublication = (marked: boolean) => { pending ||= marked }
    const first = await fetchGraphEvidence(query, key, active.signal, 1, trackPublication)
    const items = [...first.items]
    for (let nextPage = 2; nextPage <= first.total_pages; nextPage += 1) {
      if (active.signal.aborted) return
      const response = await fetchGraphEvidence(query, key, active.signal, nextPage, trackPublication)
      items.push(...response.items)
    }
    if (active.signal.aborted) return
    // 只保留答错项。
    const wrong = items.filter((item) => item.score_awarded < item.full_score).map(toRow)
    groupStudentCount.value = new Set(wrong.map(row => row.studentId)).size
    knowledgeStudentName.value = groupMode.value ? '' : wrong[0]?.studentName ?? ''
    const names = new Map(items.map(item => [item.session_id, item.session_name]))
    const bySession = new Map<number, QuestionSessionGroup>()
    for (const row of wrong) {
      let group = bySession.get(row.sessionId)
      if (!group) {
        group = { sessionId: row.sessionId, sessionName: names.get(row.sessionId) ?? `考试 ${row.sessionId}`, questions: [] }
        bySession.set(row.sessionId, group)
      }
      let question = group.questions.find(entry => entry.questionId === row.questionId)
      if (!question) {
        question = { questionId: row.questionId, bankQuestionId: row.bankQuestionId, rows: [] }
        group.questions.push(question)
      }
      question.rows.push(row)
    }
    questionSessions.value = sortSessions([...bySession.values()])
    publicationPending.value = pending
    loadState.value = 'ready'
  } catch {
    if (active.signal.aborted) return
    loadState.value = 'error'
  } finally {
    if (controller === active) controller = null
  }
}

function retry(): void {
  if (loadState.value !== 'loading') void loadKnowledgeEvidence()
}

useSemesterPublication(
  () => publicationPending.value ? curriculumScope.selectedVolumeId : null,
  () => loadState.value === 'loading',
  retry,
)

function selectQuestion(key: string): void {
  const current = selectedQuestion.value
  if (key === current?.key) return
  if (current && selectedRow.value) lastStudent.set(current.key, { row: selectedRow.value.key, top: roster.value?.scrollTop ?? 0 })
  const saved = lastStudent.get(key)
  selectedQuestionKey.value = key
  selectedRowKey.value = saved?.row ?? ''
  void nextTick(() => {
    if (roster.value && key === selectedQuestion.value?.key) roster.value.scrollTop = saved?.top ?? 0
  })
}

watch(() => selectedRow.value?.evidenceUrl, () => { imageFailed.value = false })
watch(visibleBankQuestionId, () => { original.value = null })
watch([visibleBankQuestionId, evidenceTab, originalRetry], async ([id, tab], _, onCleanup) => {
  if (!id || tab !== 'original' || original.value) return
  const active = new AbortController()
  onCleanup(() => active.abort())
  originalLoad.value = 'loading'
  try {
    const detail = await questionBankApi.getQuestion(id, active.signal)
    if (!active.signal.aborted) {
      original.value = detail
      originalLoad.value = 'ready'
    }
  } catch {
    if (!active.signal.aborted) originalLoad.value = 'error'
  }
})

function openPreview(url: string, label: string): void {
  preview.value = { url, label }
}

function closePreview(): void {
  preview.value = null
}

const questionId = ref<number | null>(null)

function redirectToOverview(): void {
  void router.replace({
    name: 'knowledge-overview',
    query: { view: 'students', student: studentId.value },
  })
}
function reloadSemester(): void {
  publicationPending.value = false
  controller?.abort()
  preview.value = null
  questionId.value = null
  lastStudent.clear()
  knowledgeStudentName.value = ''
  groupStudentCount.value = 0
  questionSessions.value = []
  selectedQuestionKey.value = ''
  selectedRowKey.value = ''
  evidenceTab.value = 'work'
  if (curriculumScope.loadState !== 'ready' || !curriculumScope.selectedVolumeId) return
  if (knowledgeMode.value || groupMode.value) void loadKnowledgeEvidence()
}
watch([() => curriculumScope.loadState, () => curriculumScope.selectedVolumeId, studentId, knowledgeKey, groupMode], reloadSemester)
watch([knowledgeMode, groupMode], ([knowledge, group]) => {
  if (!knowledge && !group) redirectToOverview()
})
onMounted(() => {
  if (!knowledgeMode.value && !groupMode.value) {
    redirectToOverview()
    return
  }
  reloadSemester()
})
onBeforeUnmount(() => {
  controller?.abort()
})
</script>

<template>
  <section class="student-evidence" aria-labelledby="student-evidence-title">
    <PageHeader title="错题作答证据" title-id="student-evidence-title">
      <template #back><BackButton :to="backTarget" :label="backDestination" /></template>
      <template #meta><span class="page-header__text" :title="evidenceSummary">{{ evidenceSummary }}</span></template>
      <template #feedback>
        <FeedbackBanner v-if="publicationPending" :tone="loadState === 'error' ? 'warning' : 'info'"
          :description="loadState === 'error' ? '更新作答证据暂时失败，当前显示上次结果。' : loadState === 'loading' ? '正在读取作答证据，当前显示上次结果。' : '当前显示上次作答证据。发布后会更新，也可以手动更新。'"
          :action-label="loadState === 'loading' ? undefined : '更新作答证据'" @action="retry" />
      </template>
    </PageHeader>
    <SemesterPrompt v-if="!curriculumScope.selectedVolumeId" />
    <StatePanel v-else-if="loadState === 'loading' && !publicationPending" kind="loading" title="正在读取学生的作答证据…" />
    <StatePanel v-else-if="loadState === 'error' && !publicationPending" kind="error"
      title="作答证据暂时无法读取。请检查服务后重试。" retry-label="重新加载" @retry="retry" />
    <StatePanel v-else-if="!selectedQuestion || !selectedRow" kind="empty"
      :title="groupMode ? '当前群体在该范围内没有答错记录。' : '该学生在该范围内没有答错记录。'">
      <template #actions><AppButton variant="secondary" @click="router.push(backTarget)">返回{{ backDestination }}</AppButton></template>
    </StatePanel>
    <div v-else class="student-evidence__workspace">
      <nav class="student-evidence__column" aria-label="考试与题号">
        <header class="student-evidence__head"><h2>考试与题号 · {{ questions.length }} 题</h2><span class="student-evidence__meta">上下键切换</span></header>
        <div class="student-evidence__scroll" @keydown="moveInList($event, '.student-evidence__row')">
          <section v-for="session in questionSessions" :key="session.sessionId" class="student-evidence__exam">
            <h3>{{ session.sessionName }}</h3>
            <button v-for="question in session.questions" :key="question.questionId" type="button"
              class="student-evidence__row app-choice-mark" :aria-pressed="selectedQuestion.key === `${session.sessionId}:${question.questionId}`"
              :tabindex="selectedQuestion.key === `${session.sessionId}:${question.questionId}` ? 0 : -1"
              @click="selectQuestion(`${session.sessionId}:${question.questionId}`)">
              <strong>第 {{ question.questionId }} 题</strong>
              <span v-if="groupMode" class="student-evidence__meta">{{ question.rows.length }} 人失分</span>
            </button>
          </section>
        </div>
      </nav>

      <nav class="student-evidence__column" aria-label="失分学生">
        <header class="student-evidence__head">
          <h2>第 {{ selectedQuestion.questionId }} 题</h2>
          <span class="student-evidence__meta">得分 / 满分</span>
        </header>
        <div ref="roster" v-content-change="selectedQuestion.key" class="student-evidence__scroll" @keydown="moveInList($event, '.student-evidence__row')">
          <button v-for="row in selectedQuestion.rows" :key="row.key" type="button"
            :tabindex="selectedRow.key === row.key ? 0 : -1"
            class="student-evidence__row app-choice-mark" :aria-pressed="selectedRow.key === row.key" @click="selectedRowKey = row.key">
            <span class="student-evidence__person">
              <strong>{{ row.studentName }}</strong>
              <small v-if="row.studentCode" class="student-evidence__meta">{{ row.studentCode }}</small>
            </span>
            <span class="student-evidence__score">{{ formatScore(row.scoreAwarded) }} / {{ formatScore(row.fullScore) }}</span>
          </button>
        </div>
      </nav>

      <section class="student-evidence__column" aria-label="作答与原题">
        <header class="student-evidence__head">
          <h2 aria-live="polite">{{ selectedRow.studentName }} <span class="student-evidence__meta">· {{ formatScore(selectedRow.scoreAwarded) }}/{{ formatScore(selectedRow.fullScore) }} 分</span></h2>
          <div class="app-segmented" role="group" aria-label="证据内容">
            <button type="button" :aria-pressed="evidenceTab === 'work'" @click="evidenceTab = 'work'">学生作答</button>
            <button type="button" :aria-pressed="evidenceTab === 'original'" @click="evidenceTab = 'original'">原题</button>
          </div>
        </header>
        <div v-show="evidenceTab === 'work'" :key="selectedRow.key" class="student-evidence__scroll student-evidence__detail" tabindex="0" aria-label="学生作答正文">
          <p class="student-evidence__meta">{{ selectedQuestion.sessionName }} · 第 {{ selectedQuestion.questionId }} 题</p>
            <p v-if="selectedRow.reason" class="student-evidence__reason">{{ selectedRow.reason }}</p>
            <p class="student-evidence__meta">{{ selectedRow.assessment }}</p>
            <StatePanel v-if="imageFailed" compact kind="error" title="作答图像暂时无法显示" retry-label="重试" @retry="imageFailed = false" />
            <template v-else-if="selectedRow.evidenceUrl">
              <img class="student-evidence__image" :src="selectedRow.evidenceUrl"
                :alt="`${selectedRow.studentName} 第 ${selectedRow.questionId} 题作答图像`" loading="lazy" @error="imageFailed = true">
              <AppIconButton label="放大作答" :icon="Maximize2" variant="secondary" aria-haspopup="dialog"
                @click="openPreview(selectedRow.evidenceUrl, `${selectedRow.studentName} · ${selectedRow.questionId}`)" />
            </template>
            <p v-else class="student-evidence__meta">暂无作答图像。</p>
        </div>
        <div v-show="evidenceTab === 'original'" :key="selectedQuestion.key" class="student-evidence__scroll student-evidence__detail" tabindex="0" aria-label="原题正文">
          <p class="student-evidence__meta">{{ selectedQuestion.sessionName }} · 第 {{ selectedQuestion.questionId }} 题</p>
            <StatePanel v-if="!visibleBankQuestionId" kind="empty" compact title="当前记录未关联题库原题。" />
            <StatePanel v-else-if="originalLoad === 'error'" kind="error" compact
              title="题库原题暂时无法读取。" retry-label="重试" @retry="originalRetry++" />
            <StatePanel v-else-if="!original" kind="loading" compact title="正在读取题库原题…" />
            <template v-else>
              <QuestionContentRenderer :blocks="original.rich_content.question_blocks" :fallback="original.question_text"
                image-alt="题目配图" fallback-tables />
              <div class="student-evidence__actions">
                <QuestionAnswerPreview :question="original" :title="`第 ${original.question_number || original.id} 题`" />
                <AppButton variant="ghost" size="small" aria-haspopup="dialog" @click="questionId = original.id">题库详情</AppButton>
              </div>
            </template>
        </div>
      </section>
    </div>

    <EvidencePreviewDialog :preview="preview" @close="closePreview" />
    <BankQuestionSheet :question-id="questionId" @close="questionId = null" />
  </section>
</template>

<style scoped>
.student-evidence { display: grid; gap: var(--page-inset-top); padding-block-end: var(--page-inset-bottom); }
.student-evidence > :not(.page-header):not(.page-header__sentinel) { margin-inline: var(--page-inset-x); }
.student-evidence__workspace {
  display: grid;
  grid-template-columns: minmax(188px, .8fr) minmax(200px, .9fr) minmax(0, 1.7fr);
  min-height: 360px;
  height: calc(100dvh - var(--page-header-height) - var(--page-inset-top) - var(--page-inset-bottom));
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-panel);
  background: var(--color-bg-surface);
  overflow: hidden;
}
.student-evidence__column { display: flex; flex-direction: column; min-width: 0; min-height: 0; overflow-wrap: anywhere; }
.student-evidence__head .app-segmented { flex: none; }
.student-evidence__row > .student-evidence__meta { flex: none; }
.student-evidence__column + .student-evidence__column { border-left: 1px solid var(--color-border-subtle); }
.student-evidence__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  min-height: var(--control-height-large);
  padding: var(--space-2) var(--space-4);
  border-bottom: 1px solid var(--color-border-subtle);
}
.student-evidence__head h2 { margin: 0; font-size: var(--font-size-body); font-weight: var(--font-weight-semibold); }
.student-evidence__scroll { flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; }
.student-evidence__exam h3 {
  position: sticky;
  top: 0;
  z-index: 1;
  padding: var(--space-2) var(--space-4);
  margin: 0;
  background: var(--color-bg-subtle);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  overflow-wrap: anywhere;
}
.student-evidence__row {
  scroll-margin-block-start: var(--control-height-large);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--space-2);
  width: 100%;
  min-height: var(--control-height-default);
  padding: var(--space-2) var(--space-4);
  border: 0;
  border-bottom: 1px solid var(--color-border-subtle);
  background: var(--color-bg-surface);
  color: var(--color-text-primary);
  text-align: left;
  font: inherit;
  font-size: var(--font-size-dense);
  cursor: pointer;
}
.student-evidence__row:hover { background: var(--color-bg-subtle); }
.student-evidence__row[aria-pressed="true"] { background: var(--color-bg-selected); color: var(--color-accent-hover); }
.student-evidence__row:focus-visible, .student-evidence__detail:focus-visible { outline-offset: -2px; }
.student-evidence__person { display: grid; min-width: 0; overflow-wrap: anywhere; }
.student-evidence__meta { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.student-evidence__score { flex: none; font-variant-numeric: tabular-nums; }
.student-evidence__detail { padding: var(--space-3) var(--space-4) var(--space-5); }
.student-evidence__detail > * { margin: 0 0 var(--space-2); }
.student-evidence__reason { font-weight: var(--font-weight-semibold); overflow-wrap: anywhere; }
.student-evidence__image { display: block; max-width: 100%; max-height: 420px; object-fit: contain; }
.student-evidence__actions { display: flex; flex-wrap: wrap; gap: var(--space-2); }
@media (max-width: 900px) {
  .student-evidence__workspace { grid-template-columns: minmax(0, 1fr); height: auto; }
  .student-evidence__column + .student-evidence__column { border-left: 0; border-top: 1px solid var(--color-border-subtle); }
  .student-evidence__scroll { max-height: 48vh; }
}
</style>
