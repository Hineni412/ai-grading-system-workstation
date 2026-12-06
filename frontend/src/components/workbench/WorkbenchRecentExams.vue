<script setup lang="ts">
import { computed } from 'vue'
import { Check, ChevronRight } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import type { RecentSessionSummary } from '../../api/workbench'
import { formatSessionDate } from '../../lib/session-date'
import { examStatusLabel } from '../../lib/session-status'
import type { ResourceState } from '../../stores/workbench'
import { gradingAllowsCompletion, overviewReadIssue, recentExamActions } from './workbench-home'
const props = defineProps<{ items: RecentSessionSummary[]; sessionId: number | null; state: ResourceState }>()
defineEmits<{ select: [id: number, path?: string]; retry: [] }>()
const notice = computed(() => overviewReadIssue(props.state, '最近考试'))
const rows = computed(() => props.items.map(item => {
  const { session, progress, review } = item
  const actions = recentExamActions(item)
  const done = !actions.length && progress.total_papers > 0
    && gradingAllowsCompletion(session.grading_state ?? session.status)
    && progress.graded_papers === progress.matched_papers
    && progress.unmatched_papers === 0 && progress.scan_issue_students === 0 && review.item_count === 0
  const showProgress = !actions.length && progress.matched_papers > progress.graded_papers
  return { item, actions, done, showProgress }
}))
</script>
<template>
  <section class="workbench-panel workbench-recent" aria-labelledby="workbench-recent-title">
    <header class="workbench-panel-heading"><h2 id="workbench-recent-title">最近考试</h2><span v-if="items.length">{{ items.length }} 场</span></header>
    <div v-if="notice" class="workbench-source-error">
      <span role="status">{{ notice }}</span><AppButton variant="secondary" size="small" aria-label="重试读取最近考试" @click="$emit('retry')">重试</AppButton>
    </div>
    <div v-if="state === 'loading' && !items.length" class="workbench-skeleton" role="status" aria-label="正在读取最近考试" aria-busy="true"><span v-for="n in 3" :key="n" /></div>
    <p v-else-if="!items.length && !notice" class="workbench-quiet">当前范围还没有考试记录</p>
    <table v-else-if="items.length" class="app-table workbench-exams-table">
      <thead><tr><th scope="col">考试</th><th scope="col">创建日期</th><th scope="col" class="is-num">答卷</th><th scope="col">进度</th><th scope="col"><span class="sr-only">操作</span></th></tr></thead>
      <tbody><tr v-for="{ item, actions, done, showProgress } in rows" :key="item.session.id">
        <td class="workbench-exams-name">
          <button type="button" :title="item.session.name" :aria-current="item.session.id === sessionId ? 'true' : undefined"
            @click="$emit('select', item.session.id)">{{ item.session.name }}</button>
        </td>
        <td class="workbench-exam-date">{{ formatSessionDate(item.session.created_at) || '日期未知' }}</td>
        <td class="is-num">{{ item.progress.total_papers }} 份</td>
        <td>
          <div v-for="action in actions" :key="action.stage" class="workbench-exam-task">
            <span>{{ action.fact }}</span>
            <AppButton variant="ghost" size="small"
              @click="$emit('select', item.session.id, `/sessions/${item.session.id}/grading-run?stage=${action.stage}`)">
              {{ action.label }} <ChevronRight :size="13" aria-hidden="true" />
            </AppButton>
          </div>
          <span v-if="done" class="workbench-prog-ok">
            <Check :size="15" aria-hidden="true" />
            {{ item.progress.discarded_papers ? `${item.progress.graded_papers} 份已完成` : '已完成' }}
          </span>
          <span v-else-if="!actions.length" class="workbench-exam-state">{{ examStatusLabel(item.session) }}</span>
          <span v-if="showProgress" class="workbench-table-progress">
            <span class="workbench-bar" aria-hidden="true"><i :style="{ width: `${item.progress.graded_papers / item.progress.matched_papers * 100}%` }" /></span>
            {{ item.progress.graded_papers }}/{{ item.progress.matched_papers }} 份已批改
          </span>
          <span v-if="item.session.kind === 'scan' && item.progress.discarded_papers > 0"
            class="workbench-exam-note">{{ item.progress.discarded_papers }} 份已弃用</span>
          <span v-if="item.session.kind === 'zhixue_import' && item.review.item_count > 0"
            class="workbench-exam-note">{{ item.review.item_count }} 项待复核</span>
        </td>
        <td class="workbench-exam-result">
          <AppButton variant="ghost" size="small" @click="$emit('select', item.session.id, '/results')">看成绩</AppButton>
        </td>
      </tr></tbody>
    </table>
  </section>
</template>
