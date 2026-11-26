<script setup lang="ts">
import { computed } from 'vue'
import AppButton from '../design-system/AppButton.vue'
import StatusBadge, { type StatusTone } from '../design-system/StatusBadge.vue'
import type { RecentSessionSummary } from '../../api/workbench'
import { formatSessionDate } from '../../lib/session-date'
import { examStatusLabel, examStatusTone } from '../../lib/session-status'
import type { SessionSummary } from '../../api/sessions'
import type { ResourceState } from '../../stores/workbench'
import { gradingAllowsCompletion, overviewReadIssue } from './workbench-home'
const props = defineProps<{ items: RecentSessionSummary[]; sessionId: number | null; state: ResourceState }>()
defineEmits<{ select: [id: number, results: boolean]; create: []; retry: [] }>()
const notice = computed(() => overviewReadIssue(props.state, '最近考试'))
function tone(session: SessionSummary): StatusTone {
  const status = examStatusTone(session)
  return status === 'done' ? 'success' : status === 'danger' ? 'danger' : status === 'run' ? 'info' : 'neutral'
}
</script>
<template>
  <section class="workbench-panel workbench-recent" aria-labelledby="workbench-recent-title">
    <header class="workbench-panel-heading"><h2 id="workbench-recent-title">最近考试</h2><span>近 5 场</span></header>
    <div v-if="notice" class="workbench-source-error">
      <span role="status">{{ notice }}</span><AppButton variant="secondary" size="small" aria-label="重试读取最近考试" @click="$emit('retry')">重试</AppButton>
    </div>
    <div v-if="state === 'loading' && !items.length" class="workbench-skeleton" role="status" aria-label="正在读取最近考试" aria-busy="true"><span v-for="n in 3" :key="n" /></div>
    <div v-else-if="!items.length && !notice" class="workbench-quiet"><p>还没有考试</p><AppButton @click="$emit('create')">新建考试</AppButton></div>
    <table v-else-if="items.length" class="app-table workbench-exams-table">
      <thead><tr><th scope="col">考试</th><th scope="col">创建日期</th><th scope="col" class="is-num">答卷</th><th scope="col">进度</th><th scope="col"><span class="sr-only">操作</span></th></tr></thead>
      <tbody><tr v-for="item in items" :key="item.session.id" :class="{ 'is-current': item.session.id === sessionId }">
        <td class="workbench-exams-name"><button class="app-text-action" type="button" :title="item.session.name" @click="$emit('select', item.session.id, false)">{{ item.session.name }}</button></td>
        <td>{{ formatSessionDate(item.session.created_at) || '日期未知' }}</td><td class="is-num">{{ item.progress.total_papers }} 份</td>
        <td><div class="workbench-prog-cell">
          <template v-if="item.progress.total_papers === 0">
            <span class="workbench-prog-none">—</span>
            <StatusBadge :tone="tone(item.session)" :label="examStatusLabel(item.session)" />
          </template>
          <span v-else-if="gradingAllowsCompletion(item.session.grading_state ?? item.session.status)
            && item.progress.graded_papers === item.progress.matched_papers
            && item.progress.unmatched_papers === 0 && item.progress.scan_issue_students === 0
            && item.review.item_count === 0" class="workbench-prog-ok">
            ✓ {{ item.progress.discarded_papers ? `${item.progress.graded_papers} 份已完成` : '已完成' }}
          </span>
          <template v-else>
            <span class="workbench-table-progress">
              <span class="workbench-bar" aria-hidden="true"><i :style="{ width: `${item.progress.matched_papers ? Math.min(100, item.progress.graded_papers / item.progress.matched_papers * 100) : 0}%` }" /></span>
              <span v-if="item.session.kind === 'scan'">已批改 {{ item.progress.graded_papers }}/{{ item.progress.matched_papers }} 份已匹配答卷</span>
              <span v-else>{{ item.progress.graded_papers }}/{{ item.progress.matched_papers }}</span>
            </span>
            <StatusBadge :tone="tone(item.session)" :label="examStatusLabel(item.session)" />
          </template>
          <StatusBadge v-if="item.session.kind === 'scan' && item.progress.unmatched_papers > 0"
            tone="warning" :label="`${item.progress.unmatched_papers} 份未匹配`" />
          <StatusBadge v-if="item.session.kind === 'scan' && item.progress.discarded_papers > 0"
            tone="neutral" :label="`${item.progress.discarded_papers} 份已弃用`" />
          <StatusBadge v-if="item.review.item_count > 0" tone="warning" :label="`待复核 ${item.review.item_count}`" />
        </div></td>
        <td><AppButton variant="ghost" @click="$emit('select', item.session.id, true)">看成绩</AppButton></td>
      </tr></tbody>
    </table>
  </section>
</template>
