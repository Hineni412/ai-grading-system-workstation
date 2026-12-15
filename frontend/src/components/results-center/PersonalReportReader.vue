<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { ResultsCenterStudent } from '../../api/results-center'
import { personalReportsApi, personalReportStatusText, type PersonalReportExam, type PersonalReportState } from '../../api/personal-reports'
import { useJobStore } from '../../stores/jobs'
import { formatClassName } from '../../utils/class-label'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import CauseDetailDrawer, { type CauseDetailTarget } from './CauseDetailDrawer.vue'
import StatePanel from '../design-system/StatePanel.vue'

const props = withDefaults(defineProps<{
  students: ResultsCenterStudent[]
  reportStates: PersonalReportState[]
  studentId: number
  sessionId: number
  reportSessionId?: number
  volumeId?: string | null
  importSession?: boolean
  revision?: number
}>(), { importSession: false })
const emit = defineEmits<{
  close: [studentId: number]
  review: [studentId: number, questionId: string, reportSessionId: number]
}>()
const jobs = useJobStore()
const currentStudentId = ref(props.studentId)
const reportSession = ref(props.reportSessionId ?? props.sessionId)
const exams = ref<PersonalReportExam[]>([])
const paper = ref<CauseDetailTarget | null>(null)
const paperExam = ref<PersonalReportExam | null>(null)
const loading = ref(false)
const error = ref('')
const message = ref('')
const exportError = ref('')
const exporting = ref(false)
const bodyError = ref(false)
const hasHtml = ref(false)
const retry = ref(0)
const examNav = ref<HTMLElement | null>(null)
const iframe = ref<HTMLIFrameElement | null>(null)
const back = ref<{ focus?: () => void } | null>(null)
const ready = ref(false)
const student = computed(() => props.students.find(s => s.student_id === currentStudentId.value))
const position = computed(() => props.students.findIndex(s => s.student_id === currentStudentId.value))
const exam = computed(() => exams.value.find(e => e.session_id === reportSession.value)
  ?? (loading.value && reportSession.value === props.sessionId
    ? props.reportStates.find(state => state.student_id === currentStudentId.value)
    : undefined))
const canRead = computed(() => exam.value && ['current', 'stale', 'old_prompt', 'missing'].includes(exam.value.status))
const src = computed(() => student.value && canRead.value ? personalReportsApi.htmlUrl(reportSession.value,
  student.value.student_id, exam.value?.status === 'missing', reportSession.value === props.sessionId, exam.value?.generated_at ?? '') : '')
let controller: AbortController | null = null
let previousOverflow = ''
async function load() {
  controller?.abort()
  const next = new AbortController()
  controller = next
  loading.value = true
  error.value = ''
  exams.value = []
  try {
    const value = await personalReportsApi.exams(currentStudentId.value, props.volumeId, next.signal)
    if (!next.signal.aborted) exams.value = value
  } catch { if (!next.signal.aborted) error.value = '本学期报告暂时无法读取，请重试。' }
  finally { if (controller === next) loading.value = false }
}
watch([currentStudentId, () => props.revision], () => void load(), { immediate: true })
watch([currentStudentId, reportSession], () => {
  message.value = ''
  exportError.value = ''
})
watch([reportSession, exams], () => {
  examNav.value?.querySelector('.active')?.scrollIntoView({block: 'nearest', inline: 'nearest'})
}, { flush: 'post' })
watch([src, retry], () => {
  paper.value = null
  ready.value = false
  bodyError.value = false
  hasHtml.value = false
})
function bodyLoaded() {
  const doc = iframe.value?.contentDocument
  hasHtml.value = doc?.contentType === 'text/html'
  bodyError.value = !hasHtml.value || !!doc?.getElementById('report-details-loading')
  ready.value = !bodyError.value
}
function move(delta: number) {
  const next = props.students[position.value + delta]
  if (next) currentStudentId.value = next.student_id
}
function handleKey(key: string, editing = false): boolean {
  if (key === 'Escape') { emit('close', currentStudentId.value); return true }
  if (editing) return false
  if (key === 'ArrowLeft') { move(-1); return true }
  if (key === 'ArrowRight') { move(1); return true }
  return false
}
function keydown(event: KeyboardEvent) {
  if (paper.value || event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  const target = event.target as Element | null
  const editing = typeof target?.closest === 'function' && Boolean(target.closest('input, textarea, select, [contenteditable="true"]'))
  if (handleKey(event.key, editing)) { event.preventDefault(); event.stopImmediatePropagation() }
}
function receive(event: MessageEvent) {
  if (event.origin !== location.origin || event.source !== iframe.value?.contentWindow) return
  if (event.data?.type === 'personal-report:evidence') {
    const chosen = exams.value.find(e => e.session_id === event.data.sessionId)
    const learner = student.value
    if (!learner || !chosen || typeof event.data.questionId !== 'string' || typeof event.data.label !== 'string') return
    paperExam.value = chosen
    paper.value = {
      kind: 'roster', title: chosen.session_name, reason: event.data.label, initialId: learner.student_id,
      questionId: event.data.questionId, students: [learner],
    }
    return
  }
  if (event.data?.type === 'personal-report:key') {
    if (['Escape', 'ArrowLeft', 'ArrowRight'].includes(event.data.key)) handleKey(event.data.key)
    return
  }
  if (reportSession.value !== props.sessionId || event.data?.type !== 'personal-report:open-review'
    || typeof event.data.questionId !== 'string') return
  emit('review', currentStudentId.value, event.data.questionId, reportSession.value)
}
async function exportHtml() {
  if (exporting.value) return
  const sid = reportSession.value
  const studentId = currentStudentId.value
  const current = () => studentId === currentStudentId.value && sid === reportSession.value
  exporting.value = true
  message.value = ''
  exportError.value = ''
  try {
    const job = await personalReportsApi.bundle([sid], [studentId], '指定1人')
    await jobs.track(job)
    if (!current()) return
    if (job.status === 'failed' || job.status === 'cancelled') {
      exportError.value = job.status === 'failed' ? '导出失败，请核对任务中心的失败原因。' : '导出已取消。'
    } else message.value = '已加入右下角任务中心，完成后在那里下载。'
  } catch {
    if (current()) exportError.value = '未能确认导出结果，请先核对任务中心。'
  } finally {
    exporting.value = false
  }
}
onMounted(() => {
  previousOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
  document.addEventListener('keydown', keydown)
  window.addEventListener('message', receive)
  void nextTick(() => back.value?.focus?.())
})
onBeforeUnmount(() => {
  controller?.abort()
  document.body.style.overflow = previousOverflow
  document.removeEventListener('keydown', keydown)
  window.removeEventListener('message', receive)
})
</script>

<template>
  <AppDialog :open="true" title="学生个人报告" layout="fullscreen" hide-header :dismissible="false">
    <section class="personal-reader" data-testid="personal-report-reader">
      <header class="personal-reader__header">
        <AppButton ref="back" variant="ghost" size="small" @click="emit('close', currentStudentId)">← 返回学生成绩（Esc）</AppButton>
        <div class="personal-reader__identity"><b>{{ student?.student_name }}</b><span>{{ student?.student_code || '无学号' }} · {{ formatClassName(student?.class_name) }}</span></div>
        <span class="personal-reader__position">第 {{ position + 1 }} / {{ students.length }} 人<span>按当前排序和筛选</span></span>
        <AppButton :disabled="position <= 0" variant="secondary" size="small" @click="move(-1)">← 上一位</AppButton>
        <AppButton :disabled="position >= students.length - 1" variant="secondary" size="small" @click="move(1)">下一位 →</AppButton>
        <FeedbackBanner v-if="message" role="status" tone="success" :description="message" />
        <FeedbackBanner v-if="exportError" tone="error" :description="exportError" />
        <div class="personal-reader__actions">
          <AppButton :disabled="!exam || !['current', 'stale', 'old_prompt'].includes(exam.status)" variant="secondary" size="small"
            :loading="exporting" loading-label="正在提交" @click="exportHtml">导出本场 HTML</AppButton>
          <AppButton :disabled="!ready || !canRead" variant="secondary" size="small" @click="iframe?.contentWindow?.print()">打印</AppButton>
        </div>
      </header>
      <nav v-if="exams.length" ref="examNav" class="personal-reader__exams" aria-label="切换考试">
        <button v-for="item in exams" :key="item.session_id" :class="['personal-reader__exam', {active: reportSession === item.session_id}]"
          :aria-pressed="reportSession === item.session_id" @click="reportSession = item.session_id">
          <b>{{ item.session_name }}</b><span>{{ item.score ?? '—' }} / {{ item.max_score }} · {{ personalReportStatusText(item) }}</span>
        </button>
      </nav>
      <div class="app-notice-group">
        <FeedbackBanner v-if="exam?.read_error" tone="info" :description="exam.read_error" />
        <FeedbackBanner v-if="exam?.status === 'stale'" tone="info" description="相关内容已修改，这份报告仍可查看和导出。需要更新时，在成绩中心「AI 整理」中勾选「更新本场已保存结果」。" />
        <FeedbackBanner v-else-if="exam?.status === 'missing' && !exam.read_error && !importSession" tone="info" description="正在查看数据版。AI 整理生成分析后可导出 HTML。" />
      </div>
      <StatePanel v-if="loading && !canRead" kind="loading" title="正在读取个人报告…" />
      <StatePanel
        v-else-if="importSession && reportSession === sessionId"
        kind="empty"
        title="导入的考试不生成个人报告"
        description="智学网导入的成绩已是教师最终分，成绩与排名在成绩明细中查看。"
      />
      <template v-else-if="canRead">
        <FeedbackBanner v-if="bodyError" tone="warning" title="报告正文未能完整加载" action-label="重新读取" @action="retry++" />
        <span v-else-if="!ready" class="personal-reader__reading" role="status">正在读取报告正文…</span>
        <iframe v-show="!bodyError || hasHtml" ref="iframe"
          :key="src + ':' + retry" :src="src" class="personal-reader__body" title="个人报告正文" @load="bodyLoaded" />
      </template>
      <StatePanel
        v-else
        :kind="error ? 'error' : 'empty'"
        :title="error ? '报告暂不可用' : exam?.status === 'unavailable' ? (exam.reason ?? '本场报告暂不可用') : '本场报告尚未生成'"
        :description="error || (exam ? '成绩与教师批语保留在成绩明细中。' : '该生在所选考试没有可查看的报告。')"
      >
        <template #actions>
          <AppButton v-if="error" variant="secondary" size="small" @click="load">重新读取</AppButton>
          <AppButton v-else-if="reportSession !== sessionId && exams.some(item => item.session_id === sessionId)"
            size="small" @click="reportSession = sessionId">返回本场报告</AppButton>
        </template>
      </StatePanel>
    </section>
  </AppDialog>
  <CauseDetailDrawer v-if="paperExam && student" :session-id="paperExam.session_id" :session-name="paperExam.session_name"
    :themes="[]" :target="paper" :class-name="student.class_name ?? ''" @close="paper = null" />
</template>

<style scoped>
.personal-reader{flex:1;min-height:0;background:var(--color-bg-app);display:flex;flex-direction:column;color:var(--color-text-primary)}
.personal-reader__header{display:flex;gap:12px;align-items:center;padding:12px 20px;background:white;border-bottom:1px solid var(--color-border-default);flex-wrap:wrap}
.personal-reader__identity{display:flex;gap:8px;align-items:baseline}.personal-reader__identity b{font-size:var(--font-size-h2)}.personal-reader__identity span,.personal-reader__position{font-size:var(--font-size-caption);color:var(--color-text-secondary)}
.personal-reader__position span{display:block}.personal-reader__actions{margin-left:auto;display:flex;gap:8px}
.personal-reader__exams{display:flex;gap:8px;overflow-x:auto;padding:12px 24px;background:#fff}.personal-reader__exam{flex-shrink:0;border:1px solid var(--color-border-default);border-radius:7px;background:white;padding:8px 14px;text-align:left;font-size:var(--font-size-dense);cursor:pointer}.personal-reader__exam span{display:block;font-size:var(--font-size-caption);color:var(--color-text-muted);margin-top:4px}.personal-reader__exam.active{border-color:var(--color-accent);background:var(--color-accent-subtle);color:var(--color-accent)}

.personal-reader__body{flex:1;min-height:0;border:0;width:100%}.personal-reader .state-panel:not([data-kind='error']){flex:1;justify-content:center;margin:24px}
.personal-reader__identity { min-width: 0; overflow-wrap: anywhere; flex-wrap: wrap; }
.personal-reader__exam { max-width: 32em; white-space: normal; overflow-wrap: anywhere; }
.personal-reader__exam:hover { border-color: var(--color-accent); }
.personal-reader__reading { padding: var(--space-2) var(--space-5); color: var(--color-text-secondary); }
</style>
