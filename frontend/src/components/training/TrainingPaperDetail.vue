<script setup lang="ts">
import { computed, ref } from 'vue'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StepProgress from '../design-system/StepProgress.vue'
import type { TrainingPaperDetail, TrainingPaperStudentRow } from '../../api/training'
import { estimatedTimeLabel, PAPER_STAGES, paperStepIndex } from '../../features/training/training-papers'

const props = defineProps<{ detail: TrainingPaperDetail; busy?: boolean; disableDismiss?: boolean }>()
const emit = defineEmits<{ action: []; viewQuestions: []; dismiss: [] }>()
const pendingOnly = ref(false)

const summary = computed(() => props.detail.summary)
const info = computed(() => PAPER_STAGES[summary.value.stage])
const isHandout = computed(() => summary.value.kind === 'handout')
const isDraftLike = computed(() => summary.value.stage === 'draft' || summary.value.stage === 'to_export')
const steps = computed(() => {
  const labels = isHandout.value ? ['审核题目', '导出讲义'] : ['审核题目', '打印试卷', '回收批改', '判定复核', '更新掌握度']
  const index = paperStepIndex(summary.value.stage, summary.value.kind)
  return {
    steps: labels.map((label, i) => ({
      id: `step-${i}`, label, available: i === index && !props.busy,
      status: (i < index || summary.value.stage === 'done' || summary.value.stage === 'exported' ? 'done' : i === index ? 'in_progress' : 'todo') as 'done' | 'in_progress' | 'todo',
    })),
    current: `step-${index}`,
  }
})
const meta = computed(() => {
  const bits = [`${summary.value.created_at.slice(5, 10).replace('-', '月')}日生成`]
  const counts = props.detail.students.map(row => row.item_count)
  const target = summary.value.question_count
  const questionCounts = []
  if (counts.length) {
    const low = Math.min(...counts)
    const high = Math.max(...counts)
    questionCounts.push(`实配 ${low === high ? high : `${low}–${high}`} 题`)
  }
  if (target != null) questionCounts.push(`目标 ${target} 题`)
  if (questionCounts.length) bits.push(questionCounts.join(' / '))
  if (summary.value.paper_mode) bits.push(summary.value.paper_mode === 'shared' ? '多人同卷' : '一人一卷')
  return bits.join(' · ')
})
const stats = computed(() => {
  const c = summary.value.counts
  if (isHandout.value) {
    return props.detail.handout
      ? [`已导出 ${props.detail.handout.exported_at.slice(0, 16).replace('T', ' ')}`, `格式 ${props.detail.handout.format.toUpperCase()}`]
      : [`${summary.value.student_count} 名学生`, '还没有导出']
  }
  if (summary.value.stage === 'draft') {
    return [`${summary.value.student_count} 名学生的草稿`, '等待审核']
  }
  if (summary.value.stage === 'to_print' || summary.value.stage === 'print_failed') {
    return [`${summary.value.student_count} 名学生的草稿`,
      c.failed_print ? `${c.failed_print} 人打印失败` : '等待打印']
  }
  const bits = [`已打印 ${c.printed}`, `已回收 ${c.returned}`]
  if (c.missing) bits.push(`未交 ${c.missing}`)
  if (c.scan_issue_pages) bits.push(`核对 ${c.scan_issue_pages} 页`)
  if (c.to_judge) bits.push(`待判定 ${c.to_judge}`)
  if (c.to_review) bits.push(`待复核 ${c.to_review} 份（${c.review_points} 点）`)
  if (c.to_publish) bits.push(`待确认 ${c.to_publish}`)
  if (c.published) bits.push(`已更新 ${c.published}`)
  return bits
})
const returnedText = (r: TrainingPaperStudentRow) =>
  r.returned === 'returned' ? '已交' : r.returned === 'missing_pages' ? '缺页' : '未交'
const judgedText = (r: TrainingPaperStudentRow) => {
  if (r.judged === 'judged') return `达成 ${r.met_count ?? 0}/${r.total_count ?? 0} 点`
  if (r.judged === 'to_review') return `待复核 ${r.review_points ?? 0} 点`
  if (r.judged === 'to_judge') return '待判定'
  if (r.judged === 'failed') return '判定失败'
  return '—'
}
const masteryText = (r: TrainingPaperStudentRow) =>
  r.mastery === 'published' ? '已更新' : r.mastery === 'to_publish' ? '待确认' : '—'
const shownRows = computed(() => props.detail.students.filter(r =>
  !pendingOnly.value || r.returned !== 'returned'
  || (r.judged != null && r.judged !== 'judged') || r.mastery === 'to_publish'))
const canDismiss = computed(() => (summary.value.counts.printed ?? 0) === 0)
</script>

<template>
  <article class="tpd">
    <header class="tpd__head">
      <div class="tpd__titlebox">
        <h2 class="tpd__title">{{ summary.title }}</h2>
        <p class="tpd__meta">{{ meta }}</p>
      </div>
      <div class="tpd__actions">
        <AppButton v-if="info.action" variant="primary" :disabled="busy" @click="emit('action')">{{ info.action }}</AppButton>
        <AppButton variant="ghost" :disabled="busy" @click="emit('viewQuestions')">查看题目</AppButton>
      </div>
    </header>

    <StepProgress :steps="steps.steps" :current="steps.current" aria-label="训练卷步骤" @select="emit('action')" />

    <div class="tpd__stats"><span v-for="s in stats" :key="s" class="tpd__stat">{{ s }}</span></div>

    <TCheckbox v-if="!isHandout && !isDraftLike" class="tpd__filter" :checked="pendingOnly"
      @change="checked => pendingOnly = checked === true">只看待处理</TCheckbox>

    <StatePanel v-if="!shownRows.length" kind="empty" compact :title="pendingOnly ? '没有待处理的学生' : '这份记录没有学生明细'">
      <template v-if="pendingOnly" #actions>
        <AppButton variant="secondary" size="small" @click="pendingOnly = false">查看全部学生</AppButton>
      </template>
    </StatePanel>
    <div v-else class="tpd__tablewrap">
      <table class="app-table tpd__table">
        <thead>
          <tr v-if="isHandout || isDraftLike"><th>学生</th><th>班级</th><th>题数</th></tr>
          <tr v-else><th>学生</th><th>班级</th><th>回收</th><th>判定</th><th>掌握度</th></tr>
        </thead>
        <tbody>
          <tr v-for="r in shownRows" :key="r.student_id">
            <td>
              {{ r.student_name }}
              <small v-if="estimatedTimeLabel(r.estimated_minutes)" class="tpd__minutes">{{ estimatedTimeLabel(r.estimated_minutes) }}</small>
            </td>
            <td>{{ r.class_label }}</td>
            <td v-if="isHandout || isDraftLike">{{ r.item_count }} 题</td>
            <template v-else>
              <td :class="{ 'is-attn': r.returned !== 'returned' }">{{ returnedText(r) }}</td>
              <td :class="{ 'is-attn': r.judged != null && r.judged !== 'judged' }">{{ judgedText(r) }}</td>
              <td :class="{ 'is-attn': r.mastery === 'to_publish' }">{{ masteryText(r) }}</td>
            </template>
          </tr>
        </tbody>
      </table>
    </div>

    <footer v-if="canDismiss" class="tpd__foot">
      <AppButton class="is-danger" variant="ghost" :disabled="disableDismiss" :loading="busy" loading-label="正在移除…" @click="emit('dismiss')">{{ summary.stage === 'exported' ? '从列表移除' : '放弃草稿' }}</AppButton>
    </footer>
  </article>
</template>

<style scoped>
.tpd { display: flex; flex: 1; flex-direction: column; gap: var(--space-3); padding: var(--space-4); overflow: auto; min-width: 0; height: 100%; overflow-wrap: anywhere; }
.tpd__titlebox { min-width: 0; }
.tpd .step-progress { overflow-x: auto; flex: none; }
.tpd__table thead { position:sticky;top:0;z-index:1;background:var(--color-bg-subtle) }
.tpd__head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
.tpd__title { font-size: 17px; font-weight: 600; margin: 0; color: var(--color-text-primary); }
.tpd__minutes { display: block; color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.tpd__meta { margin: 4px 0 0; font-size: var(--font-size-caption); color: var(--color-text-muted); }
.tpd__actions { display: flex; gap: 8px; flex: none; }
.tpd__stats { display: flex; flex-wrap: wrap; gap: 18px; padding: 10px 14px; background: var(--color-bg-subtle); border-radius: 8px; }
.tpd__stat { font-size: 13px; font-weight: 600; color: var(--color-text-secondary); }
.tpd__filter { display: flex; align-items: center; gap: 6px; font-size: 13px; color: var(--color-text-secondary); width: fit-content; }
.tpd__tablewrap { overflow: auto; border: 1px solid var(--color-border-subtle); border-radius: 8px; }
.tpd__table :is(th, td) { font-size: 13px; }
.is-attn { color: var(--color-warning); }
.tpd__foot { margin-top: auto; }
</style>
