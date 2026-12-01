<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { fetchGraphEvidence, type GraphEvidenceItem, type GraphQueryInput } from '../api/graph'
import { formatScore } from '../lib/format'
import { knowledgeLeafLabel } from '../api/question-bank'
import BackButton from '../components/design-system/BackButton.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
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
const backTarget = computed(() => ({
  name: 'knowledge-overview',
  ...(route.query.from === 'overview' && knowledgeKey.value
    ? { query: { view: 'types', focus: knowledgeKey.value } }
    : {}),
}))
const backDestination = '学情'

const loadState = ref<'loading' | 'ready' | 'error'>('loading')
const publicationPending = ref(false)
const preview = ref<{ url: string; label: string } | null>(null)
const knowledgeSessions = ref<KnowledgeSessionGroup[]>([])
const questionSessions = ref<QuestionSessionGroup[]>([])
const knowledgeStudentName = ref('')
const groupStudentCount = ref(0)
const expandedQuestions = ref<string[]>([])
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

function toggleQuestion(key: string): void {
  expandedQuestions.value = expandedQuestions.value.includes(key)
    ? expandedQuestions.value.filter((item) => item !== key)
    : [...expandedQuestions.value, key]
}

function openPreview(url: string, label: string): void {
  preview.value = { url, label }
}

function closePreview(): void {
  preview.value = null
}

// 「原题」右侧面板：复用题库详情接口与富文本渲染，只读展示，不跳路由。
const questionId = ref<number | null>(null)

function openQuestionPanel(bankQuestionId: number): void {
  questionId.value = bankQuestionId
}

function redirectToOverview(): void {
  void router.replace({
    name: 'knowledge-overview',
    query: { view: 'students', student: studentId.value },
  })
}
function reloadSemester(): void {
  publicationPending.value = false
  controller?.abort()
  if (curriculumScope.loadState !== 'ready') return
  knowledgeSessions.value = []
  questionSessions.value = []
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
  <section class="student-evidence" :class="{ 'student-evidence--group': groupMode }" aria-labelledby="student-evidence-title">
    <PageHeader
      :title="groupMode ? groupTitle : (knowledgeStudentName || '学生作答证据')"
      title-id="student-evidence-title"
    >
      <template #back><BackButton :to="backTarget" :label="backDestination" /></template>
      <template #meta>
        <template v-if="groupMode">
          <p v-if="groupLocation" class="student-evidence__meta-line">{{ groupLocation }}</p>
          <p class="student-evidence__meta-line">群体 {{ groupStudentCount }} 人答错 · 按考试与题目归类</p>
        </template>
        <p v-else-if="knowledgeMode" class="student-evidence__meta-line">{{ knowledgeLabel || knowledgeKey }} · 只看答错记录</p>
      </template>
    </PageHeader>


    <FeedbackBanner v-if="publicationPending" :tone="loadState === 'error' ? 'warning' : 'info'"
      :description="loadState === 'error' ? '更新作答证据暂时失败，当前显示上次结果。' : loadState === 'loading' ? '正在读取作答证据，当前显示上次结果。' : '当前显示上次作答证据。发布后会更新，也可以手动更新。'"
      :action-label="loadState === 'loading' ? undefined : '更新作答证据'" @action="retry" />
    <StatePanel v-if="loadState === 'loading' && !publicationPending" kind="loading" title="正在读取学生的作答证据……" />
    <StatePanel
      v-else-if="loadState === 'error' && !publicationPending"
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
              class="student-evidence__question-heading app-disclosure app-disclosure--row"
              :aria-expanded="expandedQuestions.includes(`${session.sessionId}:${question.questionId}`)"
              @click="toggleQuestion(`${session.sessionId}:${question.questionId}`)"
            >
              <strong class="app-disclosure-label">{{ question.questionId }}</strong>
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
          <Transition name="fx-disclosure">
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
          </Transition>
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

    <EvidencePreviewDialog :preview="preview" @close="closePreview" />
    <BankQuestionSheet :question-id="questionId" @close="questionId = null" />
  </section>
</template>

<style scoped>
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
.student-evidence__question-bar { display: flex; align-items: center; gap: var(--space-2); padding-right: var(--space-3); }
.student-evidence__question-bar .student-evidence__question-heading { flex: 1; min-width: 0; }
.student-evidence__original { flex: none; padding: 3px 10px; border: 1px solid var(--color-border-default); border-radius: var(--radius-control); background: var(--color-bg-surface); color: var(--color-accent-active); font-size: var(--font-size-caption); cursor: pointer; }
.student-evidence__original:hover { border-color: var(--color-accent); background: var(--color-bg-selected); }
</style>
