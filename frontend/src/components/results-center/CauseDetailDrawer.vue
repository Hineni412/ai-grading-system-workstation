<script setup lang="ts">
import { ArrowLeft } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type { CauseTheme } from '../../api/cause-overview'
import type { ResultsCenterStudent } from '../../api/results-center'
import { fetchReviewItems, type ReviewItemLike } from '../../api/review'
import type { EvidenceSource } from '../../composables/use-evidence-viewer'
import { formatScore } from '../../lib/format'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import ReviewAnswerPanel from '../review/ReviewAnswerPanel.vue'
import ReviewEvidenceViewer from '../review/ReviewEvidenceViewer.vue'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'

export type RosterStudent = Pick<ResultsCenterStudent, 'student_id' | 'student_name' | 'class_name'> & {
  student_code?: string | null
  papers?: { sessionId: number; sessionName: string; questionIds: string[] }[]
}
export type CauseDetailTarget =
  | { kind: 'question'; questionId: string }
  | { kind: 'student'; studentId: number }
  | { kind: 'roster'; title: string; questionId?: string; reason: string; students: RosterStudent[]; initialId: number }

const props = defineProps<{
  sessionId: number
  sessionName: string
  themes: CauseTheme[]
  target: CauseDetailTarget | null
  className: string
}>()
const emit = defineEmits<{ close: []; restoreFocus: [] }>()
const repeated = (entry: { question_ids: string[]; earlier: unknown[] }) => entry.question_ids.length >= 2 || entry.earlier.length > 0
const classLabel = (name: string) => /^\d+$/.test(name) ? `${name} 班` : name || '未填写班级'
const manifestation = computed(() => props.target?.kind === 'roster' ? props.target : null)
const questionId = computed(() => props.target?.kind === 'question' ? props.target.questionId : null)
const questionThemes = computed(() => props.themes.filter(t => t.questions.some(q => q.question_id === questionId.value)))
const questionStudents = computed(() => {
  const students = new Map<number, { id: number; name: string; className: string; themes: string[] }>()
  for (const theme of questionThemes.value) {
    for (const student of theme.students.filter(s => s.question_ids.includes(questionId.value!))) {
      const entry = students.get(student.student_id) ?? { id: student.student_id, name: student.student_name, className: student.class_name, themes: [] }
      entry.themes.push(theme.theme)
      students.set(entry.id, entry)
    }
  }
  return [...students.values()]
})
const studentThemes = computed(() => {
  const target = props.target
  if (target?.kind !== 'student') return []
  return props.themes.flatMap(theme => {
    const entry = theme.students.find(s => s.student_id === target.studentId)
    return entry ? [{ theme, entry }] : []
  }).sort((a, b) => Number(repeated(b.entry)) - Number(repeated(a.entry)))
})
const student = computed(() => studentThemes.value[0]?.entry ?? null)
const title = computed(() => {
  if (manifestation.value) return manifestation.value.title
  if (questionId.value) return `${questionId.value} · 错因与作答`
  return `${student.value?.student_name ?? '学生'} · 错因档案`
})

const showAllStudents = ref(false)
const showAllStudentThemes = ref(false)
const evidence = ref<{ sessionId: number; sessionName: string; questionId: string; studentId: number; studentName: string } | null>(null)
const body = ref<HTMLElement | null>(null)
const roster = ref<HTMLUListElement | null>(null)
const activeStudentIndex = computed(() => (
  manifestation.value?.students.findIndex(s => s.student_id === evidence.value?.studentId) ?? -1
))
const papers = computed(() => manifestation.value?.students[activeStudentIndex.value]?.papers ?? [])
const evidenceItem = ref<ReviewItemLike | null>(null)
const evidenceLoading = ref(false)
const evidenceError = ref('')
const evidenceSource = ref<EvidenceSource>('crop')
const evidenceComment = computed(() => {
  const text = evidenceItem.value?.deduction_reason || evidenceItem.value?.error_summary || ''
  const answer = /^objective_answer\s*=\s*(.+)$/s.exec(text)
  return answer ? `识别作答：${answer[1]}` : text || '未保存批语。'
})
let evidenceController: AbortController | null = null
function selectEvidence(sessionId: number, sessionName: string, qid: string, studentId: number, studentName: string): void {
  evidence.value = { sessionId, sessionName, questionId: qid, studentId, studentName }
}
function selectRosterStudent(entry: RosterStudent, initialQuestion?: string): void {
  const finding = manifestation.value
  if (!finding || evidence.value?.studentId === entry.student_id) return
  const previous = evidence.value
  const samePaper = entry.papers?.find(p => p.sessionId === previous?.sessionId && p.questionIds.includes(previous.questionId))
  const exam = samePaper ?? entry.papers?.[0]
  const qid = initialQuestion ?? (samePaper ? previous!.questionId : exam?.questionIds[0] ?? finding.questionId)
  if (!qid) return
  selectEvidence(exam?.sessionId ?? props.sessionId, exam?.sessionName ?? props.sessionName, qid, entry.student_id, entry.student_name)
  if (body.value) body.value.scrollTop = 0
  void nextTick(() => roster.value?.querySelector('[aria-current="true"]')?.scrollIntoView({ block: 'nearest' }))
}
function stepStudent(offset: number): void {
  const next = manifestation.value?.students[activeStudentIndex.value + offset]
  if (next) selectRosterStudent(next)
}
async function loadEvidence(): Promise<void> {
  evidenceController?.abort()
  evidenceItem.value = null
  evidenceError.value = ''
  evidenceLoading.value = false
  const selection = evidence.value
  if (!selection) return
  const current = new AbortController()
  evidenceController = current
  evidenceLoading.value = true
  try {
    const items = await fetchReviewItems(selection.sessionId, selection.questionId, {
      scope: 'all', studentId: selection.studentId, signal: current.signal,
    })
    if (current.signal.aborted) return
    evidenceItem.value = items.find(item => item.student_id === selection.studentId) ?? null
    const media = evidenceItem.value?.media
    evidenceSource.value = media?.crop_url ? 'crop' : media?.original_front_url ? 'original_front' : media?.original_back_url ? 'original_back' : 'crop'
  } catch (error) {
    if (!current.signal.aborted) evidenceError.value = error instanceof Error ? error.message : '读取作答失败'
  } finally {
    if (!current.signal.aborted) evidenceLoading.value = false
  }
}
watch(evidence, loadEvidence)
watch(() => props.target, (target) => {
  evidence.value = null
  showAllStudents.value = false
  showAllStudentThemes.value = false
  if (target?.kind === 'roster') {
    const first = target.students.find(s => s.student_id === target.initialId) ?? target.students[0]
    if (first) selectRosterStudent(first, target.questionId)
  }
}, { immediate: true })
onBeforeUnmount(() => evidenceController?.abort())
function restoreFocus(event: Event): void {
  event.preventDefault()
  emit('restoreFocus')
}
</script>

<template>
  <Sheet :open="target !== null" @update:open="value => { if (!value) emit('close') }">
    <SheetContent class="cause-drawer" :class="{ 'cause-drawer--manifestation': manifestation }" :aria-describedby="undefined" @close-auto-focus="restoreFocus">
      <SheetHeader class="cause-drawer__header">
        <SheetTitle as="h2">{{ title }}</SheetTitle>
        <p>{{ sessionName }} · {{ target?.kind === 'student' ? classLabel(student?.class_name ?? '') : className ? classLabel(className) : '全部班级' }}</p>
        <QuestionHtmlBlock v-if="manifestation?.reason" class="cause-drawer__finding" :text="manifestation.reason" inline typeset-text />
      </SheetHeader>
      <aside v-if="manifestation" class="cause-drawer__roster" aria-label="符合条件的学生">
        <div class="cause-drawer__roster-head">
          <h3>学生名单 <span>{{ manifestation.students.length }} 人</span></h3>
          <div v-if="manifestation.students.length > 1" class="cause-drawer__pager" role="group" aria-label="切换学生">
            <AppButton variant="secondary" size="small" :disabled="activeStudentIndex <= 0" @click="stepStudent(-1)">上一位</AppButton>
            <span aria-live="polite">{{ activeStudentIndex + 1 }} / {{ manifestation.students.length }}</span>
            <AppButton variant="secondary" size="small" :disabled="activeStudentIndex >= manifestation.students.length - 1" @click="stepStudent(1)">下一位</AppButton>
          </div>
        </div>
        <ul ref="roster" class="cause-drawer__roster-list">
          <li v-for="entry in manifestation.students" :key="entry.student_id">
            <button type="button" class="cause-drawer__roster-student" :aria-current="evidence?.studentId === entry.student_id ? 'true' : undefined" @click="selectRosterStudent(entry)">
              <span>{{ entry.student_name }}</span>
              <small>{{ classLabel(entry.class_name ?? '') }}<template v-if="entry.student_code"> · {{ entry.student_code }}</template></small>
            </button>
          </li>
        </ul>
      </aside>
      <div ref="body" class="cause-drawer__body">
        <template v-if="evidence">
          <nav v-if="papers.length > 1 || (papers[0]?.questionIds.length ?? 0) > 1" aria-label="切换该生答卷">
            <div v-for="paper in papers" :key="paper.sessionId" class="cause-drawer__question-line">
              <span>{{ paper.sessionId === sessionId ? '本场考试' : paper.sessionName }}</span>
              <AppButton v-for="qid in paper.questionIds" :key="qid" variant="ghost" size="small"
                :aria-pressed="paper.sessionId === evidence.sessionId && qid === evidence.questionId"
                @click="selectEvidence(paper.sessionId, paper.sessionName, qid, evidence.studentId, evidence.studentName)">{{ qid }}</AppButton>
            </div>
          </nav>
          <AppButton v-if="!manifestation" variant="ghost" size="small" @click="evidence = null"><template #leading><ArrowLeft :size="15" aria-hidden="true" /></template>{{ target?.kind === 'question' ? '返回本题错因' : '返回学生主题' }}</AppButton>
          <section class="cause-drawer__section" aria-label="学生作答证据">
            <h3>{{ evidence.studentName }} · {{ evidence.questionId }}</h3>
            <p class="cause-drawer__muted">{{ evidence.sessionName }}{{ evidence.sessionId === sessionId ? ' · 本场考试' : ' · 以前考试' }}</p>
            <StatePanel v-if="evidenceLoading" compact kind="loading" title="正在读取作答" />
            <StatePanel v-else-if="evidenceError" compact kind="error" title="作答暂时无法读取" :description="evidenceError" retry-label="重新加载" @retry="loadEvidence" />
            <template v-else-if="evidenceItem">
              <p class="cause-drawer__score">{{ evidenceItem.teacher_locked ? '教师最终分' : '当前得分' }} <strong>{{ evidenceItem.score_awarded === null ? '未记分' : formatScore(evidenceItem.score_awarded) }}</strong><template v-if="evidenceItem.score_awarded !== null"> / {{ formatScore(evidenceItem.max_score) }} 分</template></p>
              <div class="cause-drawer__sources" role="group" aria-label="作答图片来源">
                <AppButton class="is-evidence-source" variant="secondary" size="small" :aria-pressed="evidenceSource === 'crop'" :disabled="!evidenceItem.media.crop_url" @click="evidenceSource = 'crop'">裁剪证据</AppButton>
                <AppButton class="is-evidence-source" variant="secondary" size="small" :aria-pressed="evidenceSource === 'original_front'" :disabled="!evidenceItem.media.original_front_url" @click="evidenceSource = 'original_front'">原卷正面</AppButton>
                <AppButton class="is-evidence-source" variant="secondary" size="small" :aria-pressed="evidenceSource === 'original_back'" :disabled="!evidenceItem.media.original_back_url" @click="evidenceSource = 'original_back'">原卷反面</AppButton>
              </div>
              <ReviewEvidenceViewer v-if="evidenceItem.media.crop_url || evidenceItem.media.original_front_url || evidenceItem.media.original_back_url" :key="`${evidence.sessionId}:${evidence.questionId}:${evidence.studentId}`" class="cause-drawer__evidence" :item="evidenceItem" :previous-item="null" :next-item="null" :source="evidenceSource" :expandable="false" />
              <p v-else class="cause-drawer__muted">未保存作答图片，下方保留已有批语。</p>
              <div class="cause-drawer__reason"><span>已有记录</span><QuestionHtmlBlock :text="evidenceComment" typeset-text /></div>
            </template>
            <StatePanel v-else compact kind="empty" title="没有找到该生本题的作答记录" description="该主题的历史关联仍保留，当前无法展示对应作答。" />
          </section>
          <details class="cause-drawer__preview">
            <summary>查看这道题的题面与评分依据</summary>
            <ReviewAnswerPanel :key="`${evidence.sessionId}:${evidence.questionId}`" :session-id="evidence.sessionId" :question-id="evidence.questionId" embedded />
          </details>
        </template>
        <template v-else-if="questionId">
          <p class="cause-drawer__summary">{{ questionStudents.length }} 名学生涉及本题已归类错因 · {{ questionThemes.length }} 个主题</p>
          <details class="cause-drawer__preview" open>
            <summary>原题与评分依据</summary>
            <ReviewAnswerPanel :key="`${sessionId}:${questionId}`" :session-id="sessionId" :question-id="questionId" embedded />
          </details>
          <section class="cause-drawer__section">
            <h3>具体错法</h3>
            <div v-for="theme in questionThemes" :key="theme.key" class="cause-drawer__theme">
              <h4>{{ theme.theme }} <span>{{ theme.category }}</span></h4>
              <p v-for="m in theme.manifestations.filter(m => m.questions.some(q => q.question_id === questionId))" :key="m.reason" class="cause-drawer__manifestation"><QuestionHtmlBlock :text="m.reason" inline typeset-text /><span>{{ m.questions.find(q => q.question_id === questionId)?.count }} 人</span></p>
            </div>
          </section>
          <section class="cause-drawer__section">
            <h3>涉及学生 <span>{{ questionStudents.length }} 人</span></h3>
            <p class="cause-drawer__muted">点学生查看本题作答。</p>
            <button v-for="s in showAllStudents ? questionStudents : questionStudents.slice(0, 8)" :key="s.id" type="button" class="cause-drawer__student" @click="selectEvidence(sessionId, sessionName, questionId, s.id, s.name)"><span>{{ s.name }}<small>{{ classLabel(s.className) }} · {{ s.themes.join('、') }}</small></span><span class="cause-drawer__action app-action-label">查看作答</span></button>
            <AppButton v-if="questionStudents.length > 8" variant="disclosure" size="small" :aria-expanded="showAllStudents" @click="showAllStudents = !showAllStudents">{{ showAllStudents ? '收起名单' : `查看其余 ${questionStudents.length - 8} 人` }}</AppButton>
          </section>
        </template>
        <template v-else-if="target?.kind === 'student'">
          <p class="cause-drawer__summary">本场 {{ studentThemes.length }} 个主题 · 其中 {{ studentThemes.filter(x => repeated(x.entry)).length }} 个主题反复</p>
          <p class="cause-drawer__muted">反复的主题在前。点题号查看对应考试的作答。</p>
          <section v-for="{ theme, entry } in showAllStudentThemes ? studentThemes : studentThemes.slice(0, 4)" :key="theme.key" class="cause-drawer__section">
            <h3>{{ theme.theme }}</h3>
            <p class="cause-drawer__muted">{{ theme.category }}<template v-if="entry.question_ids.length >= 2"> · 本场 {{ entry.question_ids.length }} 题出现</template><template v-if="entry.earlier.length"> · 以前也错</template></p>
            <div class="cause-drawer__question-line"><span>本场考试</span><AppButton v-for="qid in entry.question_ids" :key="qid" variant="ghost" size="small" @click="selectEvidence(sessionId, sessionName, qid, entry.student_id, entry.student_name)">{{ qid }}</AppButton></div>
            <div v-for="earlier in entry.earlier" :key="earlier.session_id" class="cause-drawer__question-line"><span>{{ earlier.session_name }}</span><AppButton v-for="qid in earlier.question_ids" :key="qid" variant="ghost" size="small" @click="selectEvidence(earlier.session_id, earlier.session_name, qid, entry.student_id, entry.student_name)">{{ qid }}</AppButton></div>
          </section>
          <AppButton v-if="studentThemes.length > 4" variant="disclosure" size="small" :aria-expanded="showAllStudentThemes" @click="showAllStudentThemes = !showAllStudentThemes">{{ showAllStudentThemes ? '收起主题' : `查看其余 ${studentThemes.length - 4} 个主题` }}</AppButton>
          <StatePanel v-if="!studentThemes.length" compact kind="empty" title="该生本场没有归类的错因" />
        </template>
      </div>
    </SheetContent>
  </Sheet>
</template>

<style src="../../styles/review-evidence.css"></style>
<style src="../../styles/cause-detail-drawer.css"></style>
