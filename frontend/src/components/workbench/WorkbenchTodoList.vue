<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronRight, ListTodo } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import { taskName, taskDetail, taskOutcome } from '../shell/task-center-format'
import type { JobResponse } from '../../api/jobs'
import type { TodoReadIssue, TodoRow } from './workbench-home'
import WorkbenchReadIssue from './WorkbenchReadIssue.vue'

const props = defineProps<{
  need: TodoRow[]; waiting: TodoRow[]; overflow: number; secondary?: boolean
  examName: string; jobs: JobResponse[]; loading: boolean; failures: TodoReadIssue[]
}>()
const emit = defineEmits<{ open: [path: string]; retry: [source: TodoReadIssue['source']] }>()
const showWaiting = defineModel<boolean>('showWaiting', { default: false })
const waitingToggle = ref<HTMLButtonElement>()
const needCount = computed(() => props.need.length + props.overflow)
const waitingActive = computed(() => props.waiting.length > 0 && (showWaiting.value || !needCount.value))
const groups = computed(() => [
  { id: 'exam', title: props.examName, rows: props.need.filter(row => row.group !== 'training') },
  { id: 'training', title: '训练卷', rows: props.need.filter(row => row.group === 'training') },
  { id: 'waiting', title: '等学生交卷', rows: props.waiting },
].filter(group => group.rows.length && (group.id === 'waiting') === waitingActive.value))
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
      <ListTodo :size="18" aria-hidden="true" /><h2 id="workbench-todo-title">{{ secondary ? '其他待办' : '需要处理' }}</h2>
      <span v-if="loading && hasContent" role="status">更新中</span>
      <span v-else-if="failures.length">{{ needCount ? `已读取 ${needCount} 项` : '部分信息未读取' }}</span>
      <span v-else-if="needCount && !waiting.length">{{ needCount }} 项</span>
      <div v-if="waiting.length && needCount" class="todo-options" role="group" aria-label="待办筛选">
        <button type="button" :aria-pressed="!waitingActive" @click="showWaiting = false">待处理 {{ needCount }}</button>
        <button ref="waitingToggle" type="button" :aria-pressed="waitingActive" @click="showWaiting = true">等交卷 {{ waiting.length }}</button>
      </div>
      <AppButton v-if="waiting.length || need.some(row => row.group === 'training')" id="workbench-training-papers"
        size="small" variant="ghost" @click="emit('open', '/training/papers')">
        全部训练卷<ChevronRight :size="14" aria-hidden="true" />
      </AppButton>
    </header>
    <StatePanel v-if="loading && !hasContent" kind="loading" title="正在读取待处理事项" compact />
    <WorkbenchReadIssue v-for="issue in failures" :key="issue.source" :message="issue.message"
      :retry-label="retryLabels[issue.source]" :stale="issue.stale" @retry="emit('retry', issue.source)" />

    <section v-for="group in groups" :key="group.id" class="workbench-todo-group"
      @keydown.esc="group.id === 'waiting' && collapseWaiting()">
      <h3 class="workbench-group-title" :class="{ 'sr-only': secondary && group.id !== 'waiting' }">{{ group.title }}</h3>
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
          <AppButton :id="`workbench-open-${row.id}`" :aria-describedby="`workbench-copy-${row.id}`" size="small"
            :variant="!secondary && row === need[0] ? 'primary' : 'secondary'" @click="emit('open', row.path)">{{ row.action }}<ChevronRight :size="14" aria-hidden="true" /></AppButton>
        </div>
      </div>
    </section>
    <p v-if="overflow && !waitingActive" class="workbench-meta">还有 {{ overflow }} 份待处理</p>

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
<style scoped>
#workbench-training-papers { margin-left: auto; }
.todo-options { margin-left:auto; display:flex; padding:3px; border-radius:9px; background:var(--color-bg-subtle); }
.todo-options button { font-size:13px; padding:5px 10px; cursor:pointer; border-radius:7px; color:var(--color-text-secondary); }
.todo-options button[aria-pressed=true] { color:var(--color-accent); font-weight:600; background:var(--color-bg-surface); box-shadow:0 1px 3px #2f386420; }
#workbench-waiting { max-height:260px; overflow-y:auto; }
</style>
