<script setup lang="ts">
import { computed, ref } from 'vue'
import { Check, ChevronRight, ListTodo } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import { taskName, taskDetail, taskOutcome } from '../shell/task-center-format'
import type { JobResponse } from '../../api/jobs'
import type { TodoReadIssue, TodoRow } from './workbench-home'
import WorkbenchReadIssue from './WorkbenchReadIssue.vue'

const props = defineProps<{
  need: TodoRow[]; waiting: TodoRow[]; overflow: number
  examName: string; jobs: JobResponse[]; loading: boolean; failures: TodoReadIssue[]
}>()
const emit = defineEmits<{ open: [path: string]; retry: [source: TodoReadIssue['source']] }>()
const showWaiting = defineModel<boolean>('showWaiting', { default: false })
const waitingToggle = ref<InstanceType<typeof AppButton>>()
const waitingLimit = 2
const needCount = computed(() => props.need.length + props.overflow)
const groups = computed(() => [
  { id: 'exam', title: props.examName, rows: props.need.filter(row => row.group !== 'training') },
  { id: 'training', title: '训练卷', rows: props.need.filter(row => row.group === 'training') },
  { id: 'waiting', title: '等学生交卷', rows: showWaiting.value ? props.waiting : props.waiting.slice(0, waitingLimit) },
].filter(group => group.rows.length))
const hasContent = computed(() => groups.value.length > 0 || props.jobs.length > 0)
const retryLabels = {
  overview: '重试读取考试待办', readiness: '重试读取考试配置状态',
  analysis: '重试读取题库资料状态', training: '重试读取训练卷状态',
}
function collapseWaiting() {
  if (!showWaiting.value) return
  showWaiting.value = false
  waitingToggle.value?.focus()
}
</script>

<template>
  <section class="workbench-panel workbench-todo" aria-labelledby="workbench-todo-title">
    <header class="workbench-panel-heading">
      <ListTodo :size="20" aria-hidden="true" /><h2 id="workbench-todo-title">需要处理</h2>
      <span v-if="loading && hasContent" role="status">更新中</span>
      <span v-else-if="failures.length">{{ needCount ? `已读取 ${needCount} 项` : '部分信息未读取' }}</span>
      <span v-else-if="needCount">{{ needCount }} 项</span>
      <span v-else-if="!loading && !hasContent" class="workbench-all-clear" role="status">
        <Check :size="16" aria-hidden="true" />当前没有需要处理的事项
      </span>
    </header>
    <StatePanel v-if="loading && !hasContent" kind="loading" title="正在读取待处理事项" compact />
    <WorkbenchReadIssue v-for="issue in failures" :key="issue.source" :message="issue.message"
      :retry-label="retryLabels[issue.source]" :stale="issue.stale" @retry="emit('retry', issue.source)" />

    <section v-for="group in groups" :key="group.id" class="workbench-todo-group"
      @keydown.esc="group.id === 'waiting' && collapseWaiting()">
      <div class="workbench-group-heading">
        <h3 class="workbench-group-title">{{ group.title }}</h3>
        <AppButton v-if="group.id === 'waiting' && waiting.length > waitingLimit"
          :ref="el => waitingToggle = el as InstanceType<typeof AppButton>" size="small" variant="disclosure"
          :aria-expanded="showWaiting" aria-controls="workbench-waiting" @click="showWaiting = !showWaiting">
          {{ showWaiting ? '收起' : `查看全部 ${waiting.length} 份` }}
        </AppButton>
      </div>
      <div :id="`workbench-${group.id}`">
        <div v-for="row in group.rows" :key="row.id" class="workbench-todo-row" :data-todo="row.id">
          <StatusBadge :tone="row.tone" :label="row.module" />
          <div :id="`workbench-copy-${row.id}`" class="workbench-todo-copy">
            <strong>{{ row.title }}</strong><p>{{ row.fact }}</p>
          </div>
          <div v-if="row.progress && row.progress.total > 0" class="workbench-todo-progress">
            <span class="workbench-bar" aria-hidden="true"><i :style="{ width: `${row.progress.now / row.progress.total * 100}%` }" /></span>
            <span class="workbench-numeric">{{ row.progress.label }}</span>
          </div>
          <AppButton :id="`workbench-open-${row.id}`" :aria-describedby="`workbench-copy-${row.id}`"
            :variant="row === need[0] ? 'primary' : 'secondary'" @click="emit('open', row.path)">{{ row.action }}</AppButton>
        </div>
      </div>
    </section>
    <div v-if="waiting.length || need.some(row => row.group === 'training')" class="workbench-training-footer">
      <span v-if="overflow" class="workbench-meta">还有 {{ overflow }} 份待处理</span>
      <AppButton id="workbench-training-papers" size="small" variant="ghost" @click="emit('open', '/training/papers')">
        全部训练卷<ChevronRight :size="14" aria-hidden="true" />
      </AppButton>
    </div>

    <section v-if="jobs.length" class="workbench-todo-group">
      <h3 class="workbench-group-title">后台任务</h3>
      <div v-for="job in jobs.slice(0, 3)" :key="job.id" class="workbench-todo-row">
        <StatusBadge :tone="job.status === 'paused' ? 'warning' : 'neutral'" :label="taskOutcome(job).label" />
        <div class="workbench-todo-copy"><strong>{{ taskName(job) }}</strong><p>{{ taskDetail(job) }}</p></div>
        <div class="workbench-todo-progress">
          <span class="workbench-bar" aria-hidden="true"><i :style="{ width: `${Math.round(job.progress * 100)}%` }" /></span>
          <span class="workbench-numeric">{{ Math.round(job.progress * 100) }}%</span>
        </div>
      </div>
      <p v-if="jobs.length > 3" class="workbench-meta">还有 {{ jobs.length - 3 }} 项，见任务中心</p>
    </section>
  </section>
</template>
