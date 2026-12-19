<script setup lang="ts">
import { computed, ref } from 'vue'
import { Check, ChevronRight, ClipboardList } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StepProgress, { type StepProgressStep } from '../design-system/StepProgress.vue'
import type { WorkbenchOverview } from '../../api/workbench'
import type { ResourceState } from '../../stores/workbench'
import { examHasResults, overviewReadIssue, type TodoRow } from './workbench-home'
import { formatSessionDate } from '../../lib/session-date'
import WorkbenchReadIssue from './WorkbenchReadIssue.vue'

const props = defineProps<{
  overview: WorkbenchOverview | null; state: ResourceState; sessionId: number | null
  steps: StepProgressStep[]; current: string; compact?: boolean
  suggestions: TodoRow[]; reports: TodoRow | null; readinessFailed: boolean; readinessLoading: boolean
}>()
defineEmits<{ open: [path: string]; choose: []; select: [step: string]; retry: []; retryReadiness: [] }>()
const expanded = defineModel<'steps' | 'tools' | null>('expanded', { default: null })
const stepsToggle = ref<InstanceType<typeof AppButton>>()
const toolsToggle = ref<InstanceType<typeof AppButton>>()
const allDone = computed(() => props.steps.length > 0 && props.steps.every(step => step.status === 'done'))
const notice = computed(() => overviewReadIssue(props.state, '当前考试'))
const assembly = computed(() => props.suggestions.find(row => row.id === 'assembly'))
const imported = computed(() => props.overview?.current_session?.kind === 'zhixue_import')
const canViewResults = computed(() => {
  const progress = props.overview?.progress
  return examHasResults(props.overview?.current_session, progress)
    || (!imported.value && (progress?.unmatched_papers || progress?.discarded_papers))
})
const summary = computed(() => {
  const exam = props.overview?.current_session
  const progress = props.overview?.progress
  if (!exam) return ''
  const date = formatSessionDate(imported.value && exam.exam_date ? exam.exam_date : exam.created_at)
  return [
    date && `${date}${imported.value && exam.exam_date ? '考试' : '创建'}`,
    imported.value && '智学网成绩',
    !imported.value && progress?.total_papers && `${progress.total_papers} 份答卷`,
    !imported.value && (progress?.unmatched_papers || progress?.scan_issue_students)
      && progress.matched_papers && `${progress.matched_papers} 份已匹配`,
    !imported.value && progress?.discarded_papers && `${progress.discarded_papers} 份已弃用`,
  ].filter(Boolean).join(' · ')
})
function closeDetails() {
  if (!expanded.value) return
  const toggle = expanded.value === 'steps' ? stepsToggle : toolsToggle
  expanded.value = null
  toggle.value?.focus()
}
</script>

<template>
  <section class="workbench-panel workbench-current" :class="{ 'exam-tools': compact }" aria-labelledby="workbench-current-title">
    <header class="workbench-panel-heading">
      <ClipboardList :size="17" aria-hidden="true" /><h2 id="workbench-current-title">当前考试</h2>
      <span v-if="state === 'loading' && overview" role="status">更新中</span>
      <span v-if="compact && summary" class="workbench-meta">{{ summary }}</span>
      <div class="workbench-heading-actions">
        <AppButton id="workbench-insight" variant="ghost" size="small" @click="$emit('open', '/knowledge-overview')">查看学情<ChevronRight :size="14" aria-hidden="true" /></AppButton>
        <AppButton v-if="compact && allDone" ref="toolsToggle" variant="disclosure" size="small" :aria-expanded="expanded === 'tools'"
          aria-controls="workbench-tools" @keydown.esc="closeDetails" @click="expanded = expanded === 'tools' ? null : 'tools'">更多考试工具</AppButton>
        <AppButton v-if="allDone || compact" ref="stepsToggle" variant="disclosure" size="small" :aria-expanded="expanded === 'steps'"
          aria-controls="workbench-steps" @keydown.esc="closeDetails" @click="expanded = expanded === 'steps' ? null : 'steps'">查看步骤</AppButton>
      </div>
    </header>
    <WorkbenchReadIssue v-if="notice" :message="notice" :stale="state === 'stale-error'"
      retry-label="重试读取当前考试" @retry="$emit('retry')" />
    <StatePanel v-if="state === 'loading' && !overview" kind="loading" title="正在读取当前考试" compact />
    <StatePanel v-else-if="state !== 'error' && sessionId === null" kind="empty"
      title="点选最近考试，查看本场进度和待办" compact>
      <template #actions><AppButton size="small" @click="$emit('choose')">选择考试</AppButton></template>
    </StatePanel>
    <template v-else-if="overview?.current_session">
      <p v-if="!compact" class="workbench-exam-name" role="status">{{ overview.current_session.name }}</p>
      <p v-if="summary && !compact" class="workbench-meta">{{ summary }}</p>
      <WorkbenchReadIssue v-if="readinessFailed" message="考试配置状态暂时无法读取"
        retry-label="重试读取考试配置状态" @retry="$emit('retryReadiness')" />
      <template v-if="allDone">
        <div v-if="!compact" class="workbench-done-line app-notice" data-tone="success">
          <Check class="workbench-complete-check" :size="19" aria-hidden="true" />
          <span v-if="imported">{{ overview.progress?.matched_papers }} 名学生成绩已导入</span>
          <span v-else>{{ overview.progress?.graded_papers }} 份已匹配答卷完成批改与复核</span>
        </div>
        <div v-if="!compact" class="workbench-card-acts">
          <AppButton id="workbench-results" variant="primary" @click="$emit('open', '/results')">成绩中心<ChevronRight :size="14" aria-hidden="true" /></AppButton>
          <AppButton ref="toolsToggle" variant="disclosure" size="small" :aria-expanded="expanded === 'tools'"
            aria-controls="workbench-tools" @keydown.esc="closeDetails" @click="expanded = expanded === 'tools' ? null : 'tools'">更多考试工具</AppButton>
        </div>
        <div v-if="expanded === 'tools'" id="workbench-tools" class="workbench-tools" @keydown.esc="closeDetails">
          <AppButton id="workbench-chapters" variant="ghost" size="small" @click="$emit('open', '/question-bank?tab=exam')">章节考情<ChevronRight :size="14" aria-hidden="true" /></AppButton>
          <AppButton id="workbench-evaluation" variant="ghost" size="small" @click="$emit('open', `/results?tab=paper&session=${sessionId}`)">试卷评价<ChevronRight :size="14" aria-hidden="true" /></AppButton>
          <AppButton v-if="assembly" id="workbench-assembly" variant="ghost" size="small" @click="$emit('open', assembly.path)">{{ assembly.title }}<ChevronRight :size="14" aria-hidden="true" /></AppButton>
        </div>
      </template>
      <StatePanel v-if="readinessLoading && !allDone" kind="loading" title="正在读取考试配置" compact />
      <StepProgress v-else-if="(!allDone && !compact) || expanded === 'steps'" id="workbench-steps"
        :steps="steps" :current="current" :orientation="compact ? 'horizontal' : 'vertical'" @keydown.esc="closeDetails" @select="$emit('select', $event)" />
      <div v-if="reports" class="workbench-report-line">
        <span><b>{{ overview.personal_reports?.stale }} 人</b>的个人报告需重新生成</span>
        <AppHelpTooltip v-if="overview.personal_reports" label="个人报告状态">
          <p v-if="overview.personal_reports.current">{{ reports.fact }}</p>
          <p>{{ overview.personal_reports.stale }} 人需重新生成</p>
          <p v-if="overview.personal_reports.missing">{{ overview.personal_reports.missing }} 人未生成</p>
          <p>不计入缺考或无有效成绩的学生。</p>
        </AppHelpTooltip>
        <AppButton id="workbench-reports" variant="ghost" size="small"
          @click="$emit('open', reports.path)">{{ reports.action }}<ChevronRight :size="14" aria-hidden="true" /></AppButton>
      </div>
      <WorkbenchReadIssue v-else-if="!imported && overview.personal_reports === null && state === 'ready'"
        message="个人报告状态暂时无法读取" retry-label="重试读取个人报告状态" @retry="$emit('retry')" />
      <AppButton v-if="!compact && !allDone && canViewResults" variant="ghost" size="small"
        id="workbench-results" @click="$emit('open', '/results')">成绩中心<ChevronRight :size="14" aria-hidden="true" /></AppButton>
    </template>
  </section>
</template>
