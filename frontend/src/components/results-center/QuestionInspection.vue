<script setup lang="ts">
import { computed } from 'vue'
import { ChevronLeft, ChevronRight, ChevronsRight } from '@lucide/vue'
import type { ResultsCenterItem, ResultsCenterQuestion, ResultsCenterStudent } from '../../api/results-center'
import { formatClassName } from '../../utils/class-label'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppSelect from '../design-system/AppSelect.vue'
import AppButton from '../design-system/AppButton.vue'
import { formatScore } from './results-overview'
import { scoreStatusLabel } from './student-paper'
import { heatStyle, scoreBands, shortQuestionId, type ScoreBand, type questionSummary } from './matrix-inspection'

const props = defineProps<{
  questions: ResultsCenterQuestion[]
  question: ResultsCenterQuestion
  stats: ReturnType<typeof questionSummary>
  band: ScoreBand | null
  scope: string
  student?: ResultsCenterStudent
  rank?: string | null
  item?: ResultsCenterItem
  report: string
  studentCount: number
}>()
const emit = defineEmits<{
  select: [id: string]
  filter: [band: ScoreBand | null]
  move: [by: number]
  paper: [event: MouseEvent]
  report: [event: MouseEvent]
  collapse: []
}>()
const entry = computed(() => props.student && props.stats.entries.get(props.student.student_id))
const options = computed(() => props.questions.map(q => ({ value: q.question_id, label: shortQuestionId(q.question_id) })))
function step(by: number) {
  const index = props.questions.findIndex(q => q.question_id === props.question.question_id)
  const length = props.questions.length
  emit('select', props.questions[(index + by + length) % length]!.question_id)
}
</script>

<template>
  <aside class="question-inspect" aria-label="逐题核对">
    <div class="qi-row">
      <AppSelect aria-label="选择核对题目" :value="question.question_id" :options="options" size="small"
        @change="value => typeof value === 'string' && emit('select', value)" />
      <AppIconButton label="上一题" :icon="ChevronLeft" size="small" :disabled="questions.length < 2" @click="step(-1)" />
      <AppIconButton label="下一题" :icon="ChevronRight" size="small" :disabled="questions.length < 2" @click="step(1)" />
      <AppIconButton label="收起逐题核对" :icon="ChevronsRight" size="small" @click="emit('collapse')" />
    </div>
    <div class="qi-numbers qi-row">
      <div><small>{{ question.combined_group ? '合并均分' : scope === '全部班级' ? '全场均分' : scope === '筛选范围' ? '筛选均分' : '班级均分' }}</small>
        <strong>{{ formatScore(stats.mean) }}</strong> / {{ formatScore(question.max_score) }}</div>
      <div><small>得分率</small><strong>{{ stats.rate === null ? '—' : stats.rate + '%' }}</strong></div>
    </div>
    <div class="qi-row"><b>得分分布</b><small>{{ scope }} · 计入 {{ stats.entries.size }} 人</small></div>
    <div v-if="stats.entries.size" class="qi-meter" aria-hidden="true">
      <i v-for="b in scoreBands" v-show="stats.counts[b.key]" :key="b.key" :class="b.key" :style="{flex: stats.counts[b.key]}" />
    </div>
    <button v-for="b in scoreBands" :key="b.key" type="button" class="qi-band qi-row"
      :disabled="!stats.counts[b.key] && band !== b.key" :aria-pressed="band === b.key"
      @click="emit('filter', band === b.key ? null : b.key)">
      <i :class="b.key" />{{ b.label }}
      <span>{{ stats.counts[b.key] }} 人</span>
      <small>{{ stats.entries.size ? Math.round(100 * stats.counts[b.key] / stats.entries.size) + '%' : '—' }}</small>
    </button>
    <p v-if="stats.pendingCount">含待复核 {{ stats.pendingCount }} 人</p>
    <p v-if="stats.excluded">未计入 {{ stats.excluded }} 人（无有效得分）</p>
    <section v-if="student" class="qi-person">
      <div class="qi-row"><b>{{ student.student_name }}</b><small>{{ formatClassName(student.class_name) }}</small>
        <AppIconButton label="上一名学生" :icon="ChevronLeft" size="small" :disabled="studentCount < 2" @click="emit('move', -1)" />
        <AppIconButton label="下一名学生" :icon="ChevronRight" size="small" :disabled="studentCount < 2" @click="emit('move', 1)" />
      </div>
      <div v-if="entry" class="qi-score">
        <strong>{{ formatScore(entry.score) }}</strong> / {{ formatScore(entry.max) }} 分
        <small :style="entry.pending ? undefined : heatStyle(entry.score / entry.max)">{{ entry.pending ? '待复核' : scoreBands.find(b => b.key === entry?.band)?.label }}</small>
      </div>
      <p v-else>{{ item ? scoreStatusLabel(item.score_status) : '无记录' }}</p>
      <p><template v-if="item?.score_status === 'teacher_final'">教师已确认 · </template>总分 {{ formatScore(student.current_score) }}<template v-if="rank"> · 班内{{ rank }}</template></p>
      <div class="qi-row">
        <AppButton size="small" :disabled="!item" @click="emit('paper', $event)">查看原卷</AppButton>
        <AppButton v-if="report" size="small" :title="report" @click="emit('report', $event)">个人报告</AppButton>
      </div>
    </section>
  </aside>
</template>

<style scoped>
.question-inspect {
  flex: none; width: clamp(260px, 19vw, 316px); min-height: 0; padding: var(--space-1) 0 0 var(--space-4);
  border-left: 1px solid var(--border); overflow: auto; scrollbar-width: thin; font-size: var(--font-size-dense);
}
.qi-row { display:flex; align-items:center; gap:var(--space-1); justify-content:space-between }
.qi-row :deep(.t-select__wrap) { flex:1; min-width:0 }
.qi-row b { font-size:var(--font-size-body); overflow-wrap:anywhere }
small, p { font-size:var(--font-size-caption); color:var(--color-text-secondary) }
p { margin:var(--space-2) 0 }
.qi-numbers { padding:var(--space-3) var(--space-4); border-radius:var(--radius); background:var(--color-bg-subtle); margin:var(--space-4) 0 }
.qi-numbers small { display:block }
strong { font-size:var(--font-size-h2); font-variant-numeric:tabular-nums }
.qi-meter { display:flex; gap:3px; height:9px; border-radius:4px; overflow:hidden; margin:var(--space-3) 0 var(--space-2) }
.full { background:var(--yz-series-good) }
.partial { background:var(--yz-series-partial) }
.zero { background:var(--yz-series-zero) }
.qi-band { width:100%; padding:var(--space-2); border:0; background:transparent; border-radius:var(--radius-control); gap:var(--space-2) }
.qi-band i { width:10px; height:10px; border-radius:2px }
.qi-band span { margin-left:auto }
.qi-band small { min-width:36px; text-align:right }
.qi-band:disabled { opacity:.55 }
.qi-band:hover:not(:disabled, [aria-pressed=true]) { background:var(--color-bg-subtle) }
.qi-band[aria-pressed=true] { background:var(--color-bg-selected); color:var(--color-accent) }
.qi-person { border-top:1px solid var(--border); margin-top:var(--space-4); padding-top:var(--space-3) }
.qi-person .qi-row small { margin-right:auto }
.qi-person .qi-row:last-child > * { flex:1 }
.qi-score { margin-top:var(--space-2) }
.qi-score small { float:right; margin-top:var(--space-1); padding:3px 9px; border-radius:var(--radius-control); background:var(--color-bg-subtle) }
.qi-row :deep(.app-icon-button) { border:1px solid var(--border); }
.qi-numbers > div:last-child { border-left:1px solid var(--border); padding-inline-start:14%; flex:0 0 45%; }
.qi-person .qi-row:last-child { gap:var(--space-2); margin-top:var(--space-3); }
</style>
