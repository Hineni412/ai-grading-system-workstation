<script setup lang="ts">
import { computed } from 'vue'
import { Check, ListTodo } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import { taskName, taskDetail } from '../shell/task-center-format'
import type { JobResponse } from '../../api/jobs'
import type { TodoReadIssue, TodoRow } from './workbench-home'

const props = defineProps<{
  need: TodoRow[]; waiting?: TodoRow[]; overflow?: number
  examName?: string; jobs: JobResponse[]; loading: boolean; failures: TodoReadIssue[]
}>()
const emit = defineEmits<{ open: [path: string]; retry: [source: TodoReadIssue['source']] }>()

const examRows = computed(() => props.need.filter(row => row.group !== 'training'))
const trainingRows = computed(() => props.need.filter(row => row.group === 'training'))
const needCount = computed(() => props.need.length + (props.overflow ?? 0))
</script>

<template>
  <section class="workbench-panel workbench-todo" aria-labelledby="workbench-todo-title">
    <header class="workbench-panel-heading">
      <ListTodo :size="20" aria-hidden="true" /><h2 id="workbench-todo-title">需要处理</h2>
      <span v-if="loading">读取中</span>
      <span v-else-if="failures.length">{{ needCount ? `已读取 ${needCount} 项` : '待办状态未读取' }}</span>
      <span v-else-if="needCount">{{ needCount }} 项</span>
    </header>
    <template v-if="jobs.length">
      <h3 class="workbench-group-title">正在运行</h3>
      <div v-for="job in jobs.slice(0, 3)" :key="job.id" class="workbench-todo-row workbench-running-row">
        <StatusBadge tone="neutral" label="任务" />
        <div class="workbench-todo-copy"><strong>{{ taskName(job) }}</strong><p>{{ taskDetail(job) }}</p></div>
        <span class="workbench-bar" aria-hidden="true"><i :style="{ width: `${Math.round(job.progress * 100)}%` }" /></span>
        <span class="workbench-numeric">{{ Math.round(job.progress * 100) }}%</span>
      </div>
      <p v-if="jobs.length > 3" class="workbench-meta">还有 {{ jobs.length - 3 }} 项，见任务中心</p>
    </template>
    <template v-if="examRows.length">
      <h3 v-if="examName" class="workbench-group-title">考试 · {{ examName }}</h3>
      <div v-for="(row, index) in examRows" :key="row.id" class="workbench-todo-row" :data-todo="row.id">
        <StatusBadge :tone="row.tone" :label="row.module" />
        <div class="workbench-todo-copy"><strong>{{ row.title }}</strong><p>{{ row.fact }}</p></div>
        <AppButton :variant="index === 0 ? 'primary' : 'secondary'" @click="emit('open', row.path)">{{ row.action }}</AppButton>
      </div>
    </template>
    <template v-if="trainingRows.length || (waiting?.length ?? 0)">
      <h3 class="workbench-group-title">训练卷</h3>
      <div v-for="row in trainingRows" :key="row.id" class="workbench-todo-row" :data-todo="row.id">
        <StatusBadge :tone="row.tone" :label="row.module" />
        <div class="workbench-todo-copy"><strong>{{ row.title }}</strong><p>{{ row.fact }}</p></div>
        <template v-if="row.progress">
          <span class="workbench-bar workbench-todo-bar" aria-hidden="true"><i :style="{ width: `${row.progress.now / row.progress.total * 100}%` }" /></span>
          <span class="workbench-numeric">{{ row.progress.label }}</span>
        </template>
        <AppButton :variant="!examRows.length && row === trainingRows[0] ? 'primary' : 'secondary'" @click="emit('open', row.path)">{{ row.action }}</AppButton>
      </div>
      <p v-if="overflow" class="workbench-meta">还有 {{ overflow }} 份待处理</p>
      <template v-if="waiting?.length">
        <p class="workbench-group-title workbench-todo-waiting">等学生交卷</p>
        <div v-for="row in waiting" :key="row.id" class="workbench-todo-row" :data-todo="row.id">
          <StatusBadge :tone="row.tone" :label="row.module" />
          <div class="workbench-todo-copy"><strong>{{ row.title }}</strong><p>{{ row.fact }}</p></div>
          <template v-if="row.progress">
            <span class="workbench-bar workbench-todo-bar" aria-hidden="true"><i :style="{ width: `${row.progress.now / row.progress.total * 100}%` }" /></span>
            <span class="workbench-numeric">{{ row.progress.label }}</span>
          </template>
          <AppButton variant="secondary" @click="emit('open', row.path)">{{ row.action }}</AppButton>
        </div>
      </template>
      <AppButton variant="ghost" class="workbench-footer-link" @click="emit('open', '/training/papers')">全部训练卷 →</AppButton>
    </template>
    <div v-if="loading" class="workbench-skeleton" role="status" aria-label="正在读取待处理事项" aria-busy="true"><span v-for="n in 3" :key="n" /></div>
    <p v-else-if="!failures.length && !jobs.length && !need.length && !(waiting?.length)" class="workbench-all-clear"><Check :size="17" aria-hidden="true" />当前没有需要处理的事项</p>
    <div v-for="issue in failures" :key="issue.source" class="workbench-source-error">
      <span :id="`workbench-todo-${issue.source}-error`" role="status">{{ issue.message }}</span>
      <AppButton variant="secondary" size="small" :aria-describedby="`workbench-todo-${issue.source}-error`" @click="emit('retry', issue.source)">重试</AppButton>
    </div>
  </section>
</template>

<style scoped>
.workbench-todo-bar { flex: 0 0 96px; }
.workbench-todo-waiting { color: var(--color-text-muted); font-size: var(--font-size-caption); margin: 10px 0 2px; }
</style>
