<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, Download, Printer } from '@lucide/vue'
import { Option as TOption } from 'tdesign-vue-next'
import AppSelect from '../design-system/AppSelect.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import reportScreen from './personal-report-screen.css?inline'
import { formatScore } from './results-overview'
import type { ResultsCenterStudent } from '../../api/results-center'
import { personalReportsApi, personalReportStatusText, type PersonalReportExam, type PersonalReportState } from '../../api/personal-reports'
import { useJobStore } from '../../stores/jobs'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import AppButton from '../design-system/AppButton.vue'
import CauseDetailDrawer, { type CauseDetailTarget } from './CauseDetailDrawer.vue'
import StatePanel from '../design-system/StatePanel.vue'

const props = withDefaults(defineProps<{
  student: ResultsCenterStudent
  active: boolean
  reportStates: PersonalReportState[]
  sessionId: number
  reportSessionId?: number
  volumeId?: string | null
  importSession?: boolean
  revision?: number
}>(), { importSession: false })
const emit = defineEmits<{
  close: []
  move: [delta: number]
  review: [studentId: number, questionId: string, reportSessionId: number]
}>()
const jobs = useJobStore()
const currentStudentId = computed(() => props.student.student_id)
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
const index = computed(() => exams.value.findIndex(item => item.session_id === reportSession.value))
function examLabel(item?: PersonalReportExam) {
  if (!item) return ''
  return `${item.session_name} · ${formatScore(item.score)} / ${formatScore(item.max_score)} · ${personalReportStatusText(item)}`
}
function stepExam(by: number) {
  const item = exams.value[index.value + by]
  if (item) reportSession.value = item.session_id
}
const iframe = ref<HTMLIFrameElement | null>(null)
const ready = ref(false)
const exam = computed(() => exams.value.find(e => e.session_id === reportSession.value)
  ?? (loading.value && reportSession.value === props.sessionId
    ? props.reportStates.find(state => state.student_id === currentStudentId.value)
    : undefined))
const canRead = computed(() => exam.value && ['current', 'stale', 'old_prompt', 'missing'].includes(exam.value.status))
const src = computed(() => canRead.value ? personalReportsApi.htmlUrl(reportSession.value,
  currentStudentId.value, exam.value?.status === 'missing', reportSession.value === props.sessionId, exam.value?.generated_at ?? '') : '')
let controller: AbortController | null = null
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
watch([src, retry, () => props.revision], () => {
  paper.value = null
  ready.value = false
  bodyError.value = false
  hasHtml.value = false
})
// 阅读器内的新旧 HTML 报告共用页面语义色。只写屏幕样式，不重新加载原文或改变打印文件。
function syncReaderPalette() {
  const frame = iframe.value
  const doc = frame?.contentDocument
  if (!frame || !doc?.head || doc.contentType !== 'text/html') return
  doc.getElementById('yz-reader-palette')?.remove()
  if (!doc.querySelector('.page, html.fine')) return
  const tokens = getComputedStyle(frame)
  const palette = {
    ink: 'text-primary', muted: 'text-muted', line: 'border-default', bg: 'bg-app',
    accent: 'accent', 'accent-soft': 'accent-subtle', good: 'teacher', 'good-soft': 'teacher-subtle',
    warn: 'warning', 'warn-soft': 'warning-subtle', bad: 'danger-ink', 'bad-soft': 'danger-subtle',
  }
  const style = doc.createElement('style')
  style.id = 'yz-reader-palette'
  style.media = 'screen'
  const colors = Object.entries(palette).flatMap(([key, name]) => {
    const value = tokens.getPropertyValue('--color-' + name).trim()
    return value && CSS.supports('color', value) ? ['--' + key + ':' + value] : []
  })
  colors.push('--reader-stat-size:12px')
  for (const name of ['summary','card']) {
    const value = tokens.getPropertyValue('--yz-report-' + name).trim()
    if (CSS.supports('color',value)) colors.push('--reader-' + name + ':' + value)
  }
  style.textContent = 'html:root, html:root.fine {' + colors.join(';') + '}'
  // 新版报告内置字号，旧报告使用 reader-screen。两种来源都只调整窄屏阅读视图。
  style.textContent += '@media(max-width:480px){html:root .page .stat3 :is(.l,.sub){font-size:var(--reader-stat-size)}}'
  doc.head.append(style)
}
function bodyLoaded() {
  const doc = iframe.value?.contentDocument
  // 新报告首屏已带完整样式，加载结束时只为旧报告补上阅读器样式。
  if (doc?.querySelector('.page') && !doc.documentElement.classList.contains('fine') && !doc.getElementById('reader-screen')) {
    const style = doc.createElement('style')
    style.id = 'reader-screen'
    style.media = 'screen'
    style.textContent = reportScreen
    doc.head.append(style)
  }
  syncReaderPalette()
  hasHtml.value = doc?.contentType === 'text/html'
  bodyError.value = !hasHtml.value || !!doc?.getElementById('report-details-loading')
  ready.value = !bodyError.value
}
function receive(event: MessageEvent) {
  if (!props.active || paper.value || event.origin !== location.origin || event.source !== iframe.value?.contentWindow) return
  if (event.data?.type === 'personal-report:evidence') {
    const chosen = exams.value.find(e => e.session_id === event.data.sessionId)
    const learner = props.student
    if (!learner || !chosen || typeof event.data.questionId !== 'string' || typeof event.data.label !== 'string') return
    paperExam.value = chosen
    paper.value = {
      kind: 'roster', title: chosen.session_name, reason: event.data.label, initialId: learner.student_id,
      questionId: event.data.questionId, students: [learner],
    }
    return
  }
  if (event.data?.type === 'personal-report:key') {
    if (event.data.key === 'Escape') emit('close')
    if (event.data.key === 'ArrowLeft') emit('move', -1)
    if (event.data.key === 'ArrowRight') emit('move', 1)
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
    } else message.value = '已加入任务中心，完成后可在历史记录中下载。'
  } catch {
    if (current()) exportError.value = '未能确认导出结果，请先核对任务中心。'
  } finally {
    exporting.value = false
  }
}
onMounted(() => {
  window.addEventListener('message', receive)
})
onBeforeUnmount(() => {
  controller?.abort()
  window.removeEventListener('message', receive)
})
</script>

<template>
  <Teleport defer to="#results-report-tools">
    <div v-show="active" class="report-tools">
      <nav v-if="exams.length" aria-label="切换考试">
        <AppIconButton v-if="exams.length > 1" label="上一场考试" :icon="ChevronLeft"
          size="small" :disabled="index <= 0" @click="stepExam(-1)" />
        <AppSelect aria-label="选择考试" :value="index < 0 ? undefined : reportSession" size="small"
          :title="examLabel(exams[index])" placeholder="选择考试"
          @change="value => { if (typeof value === 'number') reportSession = value }">
          <TOption v-for="entry in exams" :key="entry.session_id" :value="entry.session_id" :label="entry.session_name" :title="examLabel(entry)">
            <div class="report-option">
              <strong>{{ entry.session_name }}</strong>
              <span>{{ formatScore(entry.score) }} / {{ formatScore(entry.max_score) }} · {{ personalReportStatusText(entry) }}</span>
            </div>
          </TOption>
        </AppSelect>
        <AppIconButton v-if="exams.length > 1" label="下一场考试" :icon="ChevronRight"
          size="small" :disabled="index < 0 || index + 1 >= exams.length" @click="stepExam(1)" />
      </nav>
      <span v-if="exam" class="report-state" :data-status="exam.status"
        :title="exam.status === 'missing' ? 'AI 整理生成分析后可导出 HTML' : undefined">
        {{ exam.status === 'missing' && !exam.read_error ? '数据版' : personalReportStatusText(exam) }}
      </span>
      <div class="report-actions">
        <AppButton :disabled="!exam || !['current', 'stale', 'old_prompt'].includes(exam.status)" variant="secondary" size="small"
          title="导出本场 HTML" aria-label="导出本场 HTML"
          :loading="exporting" loading-label="正在提交" @click="exportHtml"><Download :size="14" />导出 HTML</AppButton>
        <AppButton :disabled="!ready || !canRead" variant="secondary" size="small" @click="iframe?.contentWindow?.print()"><Printer :size="14" />打印</AppButton>
      </div>
    </div>
  </Teleport>
  <section v-show="active" class="personal-reader" aria-label="学生个人报告" data-testid="personal-report-reader">
      <div class="app-notice-group">
        <FeedbackBanner v-if="message" role="status" tone="success" :description="message" />
        <FeedbackBanner v-if="exportError" tone="error" :description="exportError" />
        <FeedbackBanner v-if="exam?.read_error" tone="info" :description="exam.read_error" />
        <FeedbackBanner v-if="exam?.status === 'stale'" tone="info" description="相关内容已修改，这份报告仍可查看和导出。需要更新时，在成绩中心「AI 整理」中勾选「更新本场已保存结果」。" />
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
        <span v-else-if="!ready" class="visually-hidden" role="status">正在读取报告正文…</span>
        <iframe v-show="!bodyError || hasHtml" ref="iframe"
          :key="src + ':' + retry + ':' + revision" :src="src" class="personal-reader__body" title="个人报告正文" @load="bodyLoaded" />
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
  <CauseDetailDrawer v-if="active && paperExam" :session-id="paperExam.session_id" :session-name="paperExam.session_name"
    :themes="[]" :target="paper" :class-name="student.class_name ?? ''" @close="paper = null" />
</template>

<style scoped>
.personal-reader{flex:1;min-height:0;background:var(--color-bg-app);display:flex;flex-direction:column;color:var(--color-text-primary)}
.report-tools, .report-tools nav, .report-actions, .report-state {
  display:flex; align-items:center; gap:var(--space-2);
}
.report-tools { justify-content:flex-end; flex-wrap:wrap; font-size:var(--font-size-dense); }
.report-tools nav { flex:1 1 144px; min-width:0; max-width:350px; gap:2px; }
.report-tools nav :deep(.t-select__wrap) { flex:1; min-width:0; }
.report-option { line-height:1.55; padding:3px 0; white-space:normal; overflow-wrap:anywhere; }
.report-option strong { font-weight:var(--font-weight-medium); }
.report-option span { display:block; color:var(--color-text-secondary); font-size:var(--font-size-caption); }
.report-actions { border-left:1px solid var(--border); padding-left:var(--space-3); margin-left:var(--space-1); }
.report-actions svg { margin-right:5px; }
.report-state { flex:none; gap:5px; color:var(--color-text-secondary); font-size:var(--font-size-caption); }
.report-state::before { content:''; width:6px; height:6px; border-radius:50%; background:currentColor; }
.report-state:is([data-status=current],[data-status=old_prompt]) { color:var(--color-success); }
.report-state[data-status=stale] { color:var(--color-warning); }
.personal-reader .app-notice-group:not(:empty) { padding:var(--space-2) var(--space-5); }
.personal-reader__body{flex:1;min-height:0;border:0;width:100%}.personal-reader .state-panel:not([data-kind='error']){flex:1;justify-content:center;margin:24px}
</style>
