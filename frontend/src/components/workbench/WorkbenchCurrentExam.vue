<script setup lang="ts">
import { computed } from 'vue'
import { Check, ChevronDown, ClipboardList } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import StepProgress, { type StepProgressStep } from '../design-system/StepProgress.vue'
import type { WorkbenchOverview } from '../../api/workbench'
import type { ResourceState } from '../../stores/workbench'
import { overviewReadIssue, type TodoRow } from './workbench-home'
import { formatSessionDate } from '../../lib/session-date'
const props = defineProps<{
  overview: WorkbenchOverview | null; state: ResourceState; sessionId: number | null
  steps: StepProgressStep[]; current: string
  suggestions: TodoRow[]; reports: TodoRow | null; reportsStale: number; reportsCurrent: number; readinessFailed: boolean
}>()
defineEmits<{ open: [path: string]; choose: []; select: [step: string]; retry: []; retryReadiness: [] }>()
const allDone = computed(() => props.steps.length > 0 && props.steps.every(step => step.status === 'done'))
const notice = computed(() => overviewReadIssue(props.state, '当前考试'))
const assembly = computed(() => props.suggestions.find(row => row.id === 'assembly'))
</script>
<template>
  <section class="workbench-panel workbench-current" aria-labelledby="workbench-current-title">
    <header class="workbench-panel-heading"><ClipboardList :size="17" aria-hidden="true" /><h2 id="workbench-current-title">当前考试</h2></header>
    <div v-if="notice" class="workbench-source-error">
      <span role="status">{{ notice }}</span><AppButton variant="secondary" size="small" aria-label="重试读取当前考试" @click="$emit('retry')">重试</AppButton>
    </div>
    <div v-if="state === 'loading' && !overview" class="workbench-skeleton" role="status" aria-label="正在读取当前考试" aria-busy="true"><span v-for="n in 3" :key="n" /></div>
    <div v-else-if="state !== 'error' && sessionId === null" class="workbench-quiet">
      <p>尚未选择考试</p><AppButton size="small" @click="$emit('choose')">选择考试</AppButton>
    </div>
    <template v-else-if="overview?.current_session">
      <p class="workbench-exam-name" :title="overview.current_session.name">{{ overview.current_session.name }}</p>
      <p class="workbench-meta">
        {{ formatSessionDate(overview.current_session.created_at) || '日期未知' }} · {{ overview.progress?.total_papers ?? '—' }} 份答卷
        <template v-if="overview.current_session.kind === 'scan' && overview.progress?.unmatched_papers">
          · {{ overview.progress.unmatched_papers }} 份未匹配
        </template>
        <template v-if="overview.current_session.kind === 'scan' && overview.progress?.discarded_papers">
          · {{ overview.progress.discarded_papers }} 份已弃用
        </template>
      </p>
      <div v-if="readinessFailed" class="workbench-source-error">
        <span role="status">考试配置状态暂时无法读取</span><AppButton variant="secondary" size="small" aria-label="重试读取考试配置状态" @click="$emit('retryReadiness')">重试</AppButton>
      </div>
      <template v-if="allDone">
        <div class="workbench-done-line app-notice">
          <Check class="workbench-complete-check" :size="19" aria-hidden="true" />
          <span v-if="overview.current_session.kind === 'zhixue_import'">{{ overview.progress?.matched_papers ?? 0 }} 名学生成绩已导入</span>
          <span v-else>{{ overview.progress?.graded_papers ?? 0 }} 份已匹配答卷完成批改与复核</span>
        </div>
        <details class="workbench-steps-more">
          <summary><ChevronDown :size="14" aria-hidden="true" />查看步骤</summary>
          <StepProgress :steps="steps" :current="current" orientation="vertical" @select="$emit('select', $event)" />
        </details>
      </template>
      <StepProgress v-else :steps="steps" :current="current" orientation="vertical" @select="$emit('select', $event)" />
      <p v-if="reportsStale > 0" class="workbench-report-line" :title="`${reportsCurrent} 人已是最新`">
        个人报告 <b>{{ reportsStale }} 人</b>需重新生成 · <button type="button" class="workbench-link-btn app-text-action" @click="$emit('open', reports?.path ?? '/results?tab=details')">去查看</button>
      </p>
      <div v-else-if="overview.current_session.kind === 'scan' && overview.personal_reports === null && state !== 'stale-error'" class="workbench-source-error">
        <span role="status">个人报告状态暂时无法读取</span><AppButton variant="secondary" size="small" aria-label="重试读取个人报告状态" :disabled="state === 'loading'" @click="$emit('retry')">重试</AppButton>
      </div>
      <div v-if="allDone" class="workbench-card-acts">
        <AppButton variant="primary" @click="$emit('open', '/results')">成绩中心</AppButton>
        <details class="workbench-steps-more"><summary><ChevronDown :size="14" aria-hidden="true" />更多考试工具</summary>
          <div class="workbench-card-acts">
            <AppButton variant="ghost" @click="$emit('open', '/question-bank?tab=exam')">章节考情</AppButton>
            <AppButton v-if="assembly" variant="ghost" @click="$emit('open', assembly.path)">{{ assembly.title }}</AppButton>
            <AppButton variant="ghost" @click="$emit('open', `/results?tab=paper&session=${sessionId}`)">试卷评价</AppButton>
          </div>
        </details>
      </div>
      <AppButton v-else variant="ghost" class="workbench-footer-link" @click="$emit('open', '/results')">成绩中心 →</AppButton>
    </template>
  </section>
</template>
