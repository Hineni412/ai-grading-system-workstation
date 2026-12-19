<script setup lang="ts">
import { computed } from 'vue'
import { Check, ChevronDown, ChevronRight, Undo2 } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import type { RecentSessionSummary } from '../../api/workbench'
import { formatSessionDate } from '../../lib/session-date'
import { examStatusLabel } from '../../lib/session-status'
import type { ResourceState } from '../../stores/workbench'
import { examHasResults, gradingAllowsCompletion, overviewReadIssue, recentExamActions } from './workbench-home'
import WorkbenchReadIssue from './WorkbenchReadIssue.vue'

const props = defineProps<{
  items: RecentSessionSummary[]; sessionId: number | null; state: ResourceState
  undoLabel: string; selectionError: string; currentAction?: { action: string; path: string }
}>()
defineEmits<{ select: [id: number, path?: string]; retry: []; undo: []; choose: []; prepareResults: [] }>()
const notice = computed(() => overviewReadIssue(props.state, '最近考试'))
const quantityLabel = computed(() => {
  const imported = props.items.filter(item => item.session.kind === 'zhixue_import').length
  if (!imported) return '答卷'
  return imported === props.items.length ? '导入人数' : '答卷/人数'
})
function nextAction({ session, progress }: RecentSessionSummary, current: boolean) {
  if (examHasResults(session, progress)) return { action: '看成绩', path: '/results' }
  // 即使还没出分，成绩中心仍可认领或查看弃用的答卷。
  if (session.kind === 'scan') {
    if (progress.unmatched_papers) return { action: '待认领答卷', path: '/results' }
    if (progress.discarded_papers) return { action: '已弃用答卷', path: '/results' }
  }
  if (current && props.currentAction) return props.currentAction
  if (session.kind === 'scan' && progress.total_papers) return { action: '看进度', path: `/sessions/${session.id}/grading-run` }
  return { action: '考试配置', path: '/sessions' }
}
const rows = computed(() => props.items.map(item => {
  const { session, progress, review } = item
  const actions = recentExamActions(item)
  const imported = session.kind === 'zhixue_import'
  const current = session.id === props.sessionId
  const done = !actions.length && progress.matched_papers > 0 && examHasResults(session, progress) && !review.item_count && (imported || (
    gradingAllowsCompletion(session.grading_state ?? session.status)
    && progress.graded_papers === progress.matched_papers
    && !progress.unmatched_papers && !progress.scan_issue_students
  ))
  const showProgress = !imported && !actions.length && progress.matched_papers > progress.graded_papers
  let label = examStatusLabel(session)
  if (imported) label = progress.matched_papers ? '已导入' : '未导入成绩'
  else if (!progress.total_papers) label = '未上传答卷'
  else if (progress.discarded_papers === progress.total_papers) label = ''
  return { session, progress, review, actions, done, showProgress, label, current, imported, next: nextAction(item, current) }
}))

function moveFocus(event: KeyboardEvent, index: number) {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  const last = rows.value.length - 1
  const positions: Record<string, number> = { ArrowUp: Math.max(0, index - 1), ArrowDown: Math.min(last, index + 1), Home: 0, End: last }
  const target = positions[event.key]
  if (target === undefined) return
  event.preventDefault()
  document.getElementById(`workbench-exam-${rows.value[target]?.session.id}`)?.focus()
}
</script>

<template>
  <section class="workbench-panel workbench-recent" aria-labelledby="workbench-recent-title">
    <header class="workbench-panel-heading">
      <h2 id="workbench-recent-title">最近考试</h2>
      <span v-if="items.length">{{ items.length }} 场</span>
      <span v-if="items.length && state === 'loading'" role="status">更新中</span>
      <div class="workbench-heading-actions">
        <AppButton v-if="undoLabel" variant="ghost" size="small" @click="$emit('undo')">
          <template #leading><Undo2 :size="15" aria-hidden="true" /></template>{{ undoLabel }}
        </AppButton>
        <AppButton v-if="items.length && sessionId !== null" variant="ghost" size="small" @click="$emit('choose')">
          切换考试<ChevronDown :size="14" aria-hidden="true" />
        </AppButton>
      </div>
    </header>
    <WorkbenchReadIssue v-if="notice" :message="notice" :stale="state === 'stale-error'"
      retry-label="重试读取最近考试" @retry="$emit('retry')" />
    <WorkbenchReadIssue v-if="selectionError" :message="selectionError" retry-label="重新读取考试列表" @retry="$emit('retry')" />
    <StatePanel v-if="state === 'loading' && !items.length" kind="loading" title="正在读取最近考试" compact />
    <StatePanel v-else-if="!items.length && !notice" kind="empty" title="当前范围还没有考试记录" compact>
      <template #actions><AppButton size="small" @click="$emit('choose')">切换考试或学期</AppButton></template>
    </StatePanel>
    <table v-else-if="items.length" class="app-table app-table--interactive workbench-exams-table" aria-labelledby="workbench-recent-title">
      <caption class="sr-only">点击考试名称切换考试，聚焦名称后可用上下键移动，回车选择。</caption>
      <thead>
        <tr>
          <th scope="col" class="app-choice-heading">考试</th><th scope="col">创建日期</th>
          <th scope="col" class="is-num">{{ quantityLabel }}</th><th scope="col">进度</th><th scope="col">操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="({ session, progress, review, actions, done, showProgress, label, current, imported, next }, index) in rows"
          :key="session.id" class="app-choice-mark" :class="{ 'is-current': current }">
          <td class="workbench-exams-name">
            <div>
              <button :id="`workbench-exam-${session.id}`" type="button" :aria-current="current ? 'true' : undefined"
                :elementtiming="index === 0 ? 'workbench-recent' : undefined"
                :title="current ? session.name : `切换到${session.name}`" @keydown="moveFocus($event, index)"
                @click="$emit('select', session.id)">{{ session.name }}</button>
              <StatusBadge v-if="current" tone="info" label="当前" />
            </div>
          </td>
          <td class="workbench-exam-date">{{ formatSessionDate(session.created_at) }}</td>
          <td class="is-num">
            <template v-if="imported && progress.matched_papers">{{ progress.matched_papers }} 人</template>
            <template v-else-if="!imported && progress.total_papers">{{ progress.total_papers }} 份</template>
          </td>
          <td>
            <div v-for="action in actions" :key="action.stage" class="workbench-exam-task">
              <span>{{ action.fact }}</span>
              <AppButton :id="`workbench-${action.stage}-${session.id}`" variant="ghost" size="small"
                :aria-describedby="`workbench-exam-${session.id}`"
                @click="$emit('select', session.id, `/sessions/${session.id}/grading-run?stage=${action.stage}`)">
                {{ action.label }}<ChevronRight :size="13" aria-hidden="true" />
              </AppButton>
            </div>
            <span v-if="done" class="workbench-prog-ok">
              <Check :size="15" aria-hidden="true" />
              {{ imported ? '成绩已导入' : progress.discarded_papers ? `${progress.graded_papers} 份已完成` : '已完成' }}
            </span>
            <span v-else-if="!actions.length && label" class="workbench-exam-state">{{ label }}</span>
            <span v-if="showProgress" class="workbench-table-progress">
              <span class="workbench-bar" aria-hidden="true"><i :style="{ width: `${progress.graded_papers / progress.matched_papers * 100}%` }" /></span>
              {{ progress.graded_papers }}/{{ progress.matched_papers }} 份已批改
            </span>
            <span v-if="!imported && progress.discarded_papers" class="workbench-exam-note">{{ progress.discarded_papers }} 份已弃用</span>
            <span v-if="imported && review.item_count" class="workbench-exam-note">{{ review.item_count }} 项待复核</span>
          </td>
          <td class="workbench-exam-result">
            <AppButton :id="`workbench-next-${session.id}`" variant="ghost" size="small" :aria-describedby="`workbench-exam-${session.id}`"
              @pointerenter="current && next.path === '/results' && $emit('prepareResults')"
              @focus="current && next.path === '/results' && $emit('prepareResults')"
              @click="$emit('select', session.id, next.path)">{{ next.action }}<ChevronRight :size="14" aria-hidden="true" /></AppButton>
          </td>
        </tr>
      </tbody>
    </table>
  </section>
</template>
