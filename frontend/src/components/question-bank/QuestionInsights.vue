<script setup lang="ts">
import { computed, watch } from 'vue'
import { knowledgeLeafLabel, type QuestionBankListItem } from '../../api/question-bank'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useMasteryOverviewStore } from '../../stores/mastery-overview'
import { buildQuestionInsight } from './question-insights'
import '../../styles/knowledge-overview.css'

const props = withDefaults(defineProps<{
  question: QuestionBankListItem
  brief?: boolean
  mode?: 'summary' | 'detail' | 'full'
}>(), { mode: 'summary' })
const curriculum = useCurriculumScopeStore()
const mastery = useMasteryOverviewStore()

watch([() => curriculum.selectedVolumeId, () => mastery.scopeSelection], ([volume]) => {
  // 题卡摘要已发起读取，展开区复用同一份结果。
  if (!volume || props.mode === 'detail') return
  if (mastery.loadState === 'idle') void mastery.peek(volume)
  mastery.ensureKeySteps(volume)
}, { immediate: true })

const insight = computed(() => buildQuestionInsight(props.question, {
  loadState: mastery.loadState,
  hasOverview: mastery.overview != null,
  examUsesByQuestion: mastery.examUsesByQuestion,
  typeNodeByKey: mastery.typeNodeByKey,
  keyStepState: mastery.keyStepState,
  keyStepStats: mastery.keyStepStats,
}))

const pct = (value: number | null | undefined) => value == null ? '—' : `${Math.round(value * 100)}%`
const tone = (value: number | null | undefined) => value == null ? '' : value < .4 ? 'is-danger' : value < .6 ? 'is-warning' : value < .8 ? 'is-accent' : 'is-success'

const examRate = computed(() => {
  const rows = insight.value.exam.rows
  if (!rows.length) return null
  if (rows.length === 1) return rows[0]?.rate ?? null
  const rates = rows.map(row => row.rate).filter((rate): rate is number => rate !== null)
  return rates.length ? Math.min(...rates) : null
})

const topStep = computed(() => {
  let best: (typeof insight.value.steps.rows)[number] | null = null
  for (const row of insight.value.steps.rows) {
    if (!best || row.repeated > best.repeated || (row.repeated === best.repeated && row.rate > best.rate)) best = row
  }
  return best
})

const stepGroups = computed(() => {
  const rows = insight.value.steps.rows
  if (rows.length <= 4) return [rows]
  const middle = Math.ceil(rows.length / 2)
  return [rows.slice(0, middle), rows.slice(middle)]
})

const tierTotal = computed(() => {
  const dist = insight.value.type.distribution
  if (!dist) return 0
  return Math.max(insight.value.type.evidenced, dist.weak + dist.unsteady + dist.stable + dist.insufficient, 1)
})
const tierWidth = (count: number) => `${(count / tierTotal.value) * 100}%`

const hasTypeDetails = computed(() => insight.value.type.evidenced > 0 || insight.value.type.mastery !== null)
const showExamItem = computed(() => insight.value.exam.state !== 'ready' || insight.value.exam.rows.length > 0)
const showTypeItem = computed(() => insight.value.type.state === 'loading'
  || insight.value.type.state === 'unavailable' || hasTypeDetails.value)
const showStepsItem = computed(() => {
  const steps = insight.value.steps
  if (steps.state === 'loading' || steps.state === 'unavailable') return true
  return Boolean(topStep.value?.repeated)
})
const showFrequencyItem = computed(() => insight.value.frequency !== null)
const hasExamDetails = computed(() => insight.value.exam.rows.length > 0
  || (props.mode === 'detail' && showFrequencyItem.value))
const showSummary = computed(() => props.mode !== 'detail'
  && (showExamItem.value || showTypeItem.value || showStepsItem.value || (!props.brief && showFrequencyItem.value)))
const showDetail = computed(() => props.mode !== 'summary'
  && (hasExamDetails.value || hasTypeDetails.value || insight.value.steps.rows.length > 0))

const TIPS = {
  exam: '本学期所选学生在考试中作答这道原题的得分率。有效得分合计 ÷ 对应满分合计。',
  type: '本题主题型在所选学生中的群体掌握度。需关注人数为明显薄弱与还不稳之和，分母为有证据的学生数。',
  steps: '统计本题关联的关键步骤在同主题型下的独立失分人数，分母为该步骤有作答记录的人数。学生在至少两道不同小问的同一步独立失分时计为反复。至少两个题型的独立失分率达到 30% 时标为共性。',
  frequency: '同主题型、同难度档的题在该阶段同源卷组中的覆盖比例，剔除本题所在卷组。',
}
</script>

<template>
  <div v-if="showSummary || showDetail" class="qb-insights">
    <p v-if="showSummary" class="qb-insight-line">
      <span v-if="showExamItem" class="qb-insight-item" :title="TIPS.exam">
        <span class="qb-insight-k">{{ brief ? '本题' : '本校' }}</span>
        <span v-if="insight.exam.state === 'loading'" class="qb-insight-mute">读取中…</span>
        <span v-else-if="insight.exam.state === 'unavailable'" class="qb-insight-mute">暂不可用</span>
        <template v-else>
          <span v-if="!brief || examRate === null">考过 {{ insight.exam.rows.length }} 次</span>
          <template v-if="examRate !== null">
            <span>{{ insight.exam.rows.length > 1 ? '最低得分率' : '得分率' }}</span>
            <strong class="qb-insight-v" :class="tone(examRate)">{{ pct(examRate) }}</strong>
          </template>
        </template>
      </span>
      <span v-if="showTypeItem" class="qb-insight-item" :title="TIPS.type">
        <span class="qb-insight-k">题型掌握度</span>
        <span v-if="insight.type.state === 'loading'" class="qb-insight-mute">读取中…</span>
        <span v-else-if="insight.type.state === 'unavailable'" class="qb-insight-mute">暂不可用</span>
        <template v-else>
          <strong v-if="insight.type.mastery !== null" class="qb-insight-v" :class="tone(insight.type.mastery)">{{ pct(insight.type.mastery) }}</strong>
          <span v-if="insight.type.evidenced && (!brief || insight.type.mastery === null)" class="qb-insight-mute">需关注 {{ insight.type.need }}/{{ insight.type.evidenced }}</span>
          <span v-if="!brief && insight.type.evidenced && insight.type.distribution" class="overview-tier-bar qb-insight-bar" aria-hidden="true">
            <i class="is-weak" :style="{ width: tierWidth(insight.type.distribution.weak) }" />
            <i class="is-unsteady" :style="{ width: tierWidth(insight.type.distribution.unsteady) }" />
            <i class="is-stable" :style="{ width: tierWidth(insight.type.distribution.stable) }" />
            <i class="is-insufficient" :style="{ width: tierWidth(insight.type.distribution.insufficient) }" />
          </span>
        </template>
      </span>
      <span v-if="showStepsItem" class="qb-insight-item" :title="TIPS.steps">
        <span class="qb-insight-k">卡点</span>
        <span v-if="insight.steps.state === 'loading'" class="qb-insight-mute">读取中…</span>
        <span v-else-if="insight.steps.state === 'unavailable'" class="qb-insight-mute">暂不可用</span>
        <template v-else-if="topStep"><span class="qb-insight-v is-warning">{{ topStep.name }} {{ topStep.repeated }}人反复</span><em v-if="topStep.common" class="qb-insight-badge">共性</em></template>
      </span>
      <span v-if="!brief && insight.frequency" class="qb-insight-item" :title="TIPS.frequency">
        <span class="qb-insight-k">考频</span>
        期末 <strong class="qb-insight-freq" :class="{ 'qb-insight-mute': insight.frequency.final === null }">{{ pct(insight.frequency.final) }}</strong>
        期中 <strong class="qb-insight-freq" :class="{ 'qb-insight-mute': insight.frequency.midterm === null }">{{ pct(insight.frequency.midterm) }}</strong>
      </span>
    </p>
    <div v-if="showDetail" class="qb-insight-detail"
      :class="{ 'has-steps': insight.steps.rows.length, 'has-context': hasExamDetails || hasTypeDetails,
        'is-short': insight.steps.rows.length <= 3 && hasExamDetails && hasTypeDetails }">
      <section v-if="hasExamDetails" :title="TIPS.exam">
        <h4 v-if="insight.exam.rows.length">本校作答 <small>考过 {{ insight.exam.rows.length }} 次</small></h4>
        <p v-for="row in insight.exam.rows" :key="`${row.session}|${row.label}`" class="qb-insight-use">
          <span class="qb-insight-use__name">{{ row.session }} · 第 {{ row.label }} 题</span>
          <template v-if="row.rate !== null">
            <strong class="qb-insight-v" :class="tone(row.rate)">{{ pct(row.rate) }}</strong>
            <i class="qb-insight-use__bar" aria-hidden="true"><i :class="tone(row.rate)" :style="{ width: `${row.rate * 100}%` }" /></i>
          </template>
        </p>
        <p v-if="mode === 'detail' && insight.frequency" :title="TIPS.frequency">
          考频　期末 <strong>{{ pct(insight.frequency.final) }}</strong> · 期中 <strong>{{ pct(insight.frequency.midterm) }}</strong>
        </p>
      </section>
      <section v-if="hasTypeDetails" :title="TIPS.type">
        <h4>本题型学情 <small v-if="insight.type.name">{{ knowledgeLeafLabel(insight.type.name).replace(/^题型[·：:]\s*/, '') }}</small></h4>
        <p class="qb-insight-mastery">
          <strong v-if="insight.type.mastery !== null" class="qb-insight-v" :class="tone(insight.type.mastery)">掌握度 {{ pct(insight.type.mastery) }}</strong>
          <span v-if="insight.type.evidenced">需关注 {{ insight.type.need }}/{{ insight.type.evidenced }} 人</span>
        </p>
        <template v-if="insight.type.evidenced && insight.type.distribution">
          <span class="overview-tier-bar" aria-hidden="true">
            <i class="is-weak" :style="{ width: tierWidth(insight.type.distribution.weak) }" />
            <i class="is-unsteady" :style="{ width: tierWidth(insight.type.distribution.unsteady) }" />
            <i class="is-stable" :style="{ width: tierWidth(insight.type.distribution.stable) }" />
            <i class="is-insufficient" :style="{ width: tierWidth(insight.type.distribution.insufficient) }" />
          </span>
          <p class="qb-insight-mute qb-insight-tiers">
            <span>明显薄弱 {{ insight.type.distribution.weak }}</span><span>还不稳 {{ insight.type.distribution.unsteady }}</span>
            <span>较稳定 {{ insight.type.distribution.stable }}</span><span>证据不足 {{ insight.type.distribution.insufficient }}</span>
          </p>
        </template>
      </section>
      <section v-if="insight.steps.rows.length" class="qb-insight-steps" :title="TIPS.steps">
        <h4>关键步骤失分 <small>按解题顺序 · {{ insight.steps.rows.length }} 项</small></h4>
        <div class="qb-step-groups">
          <div v-for="(group, column) in stepGroups" :key="column" class="qb-step-group">
            <div class="qb-step-line qb-step-head" aria-hidden="true">
              <span>关键步骤</span><span>独立失分</span><span>反复</span>
            </div>
            <div v-for="(row, index) in group" :key="row.key" class="qb-step-line"
              :class="{ 'is-repeated': row.repeated > 0 && row.key === topStep?.key }">
              <span class="qb-step-name">
                <span>{{ column * Math.ceil(insight.steps.rows.length / 2) + index + 1 }}</span>
                <span>{{ row.name }}<em v-if="row.common" class="qb-insight-badge">共性</em></span>
              </span>
              <span><span class="sr-only">独立失分 </span>{{ row.independent }}<span class="qb-insight-mute">/{{ row.observed }}</span></span>
              <span><span class="sr-only">反复 </span>{{ row.repeated }} 人</span>
            </div>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.qb-insights { display: grid; gap: var(--space-2); min-width: 0; }
.qb-inline-card__detail-bar .qb-insight-line { border: 0; margin: 0; padding: 0; row-gap: var(--space-1); }
.qb-insight-line { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; margin: 7px 0 0; padding-top: 7px; border-top: 1px solid var(--color-border-subtle); font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.qb-insight-item { display: inline-flex; align-items: center; gap: 4px; min-width: 0; overflow-wrap: anywhere; flex-wrap: wrap; }
.qb-insight-k { color: var(--color-text-muted); }
.qb-insight-mute { color: var(--color-text-muted); }
.qb-insight-v { font-weight: var(--font-weight-semibold); }
.qb-insight-v.is-danger, .qb-insight-use__bar i.is-danger { color: var(--color-danger); }
.qb-insight-v.is-warning, .qb-insight-use__bar i.is-warning { color: var(--color-warning); }
.qb-insight-v.is-accent, .qb-insight-use__bar i.is-accent { color: var(--color-accent); }
.qb-insight-v.is-success, .qb-insight-use__bar i.is-success { color: var(--color-success); }
.qb-insight-freq { font-weight: var(--font-weight-semibold); color: var(--color-text-primary); }
.qb-insight-badge { font-style: normal; font-size: var(--font-size-caption); padding: 0 4px; margin-left: 3px; border-radius: 4px; border: 1px solid var(--color-warning); color: var(--color-warning); line-height: 1.4; }
.qb-insight-bar { flex: none; width: 40px; height: 4px; }
.qb-insights:has(.qb-insight-detail) { container: insights / inline-size; }
.qb-insight-detail {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 16rem), 1fr));
  gap: var(--space-2) var(--space-4);
  padding: var(--space-3);
  border-radius: var(--radius-panel);
  background: var(--color-bg-subtle);
  font-size: var(--font-size-caption);
  color: var(--color-text-secondary);
  font-variant-numeric: tabular-nums;
}
.qb-insight-detail section { min-width: 0; overflow-wrap: anywhere; }
.qb-insight-detail h4 { margin: 0 0 var(--space-1); font-size: var(--font-size-dense); font-weight: var(--font-weight-semibold); color: var(--color-text-primary); }
.qb-insight-detail small { font-size: var(--font-size-caption); font-weight: var(--font-weight-regular); color: var(--color-text-muted); margin-left: var(--space-1); }
.qb-insight-detail p { margin: 3px 0; }
.qb-insight-mastery, .qb-insight-tiers { display: flex; align-items: baseline; gap: 2px var(--space-3); flex-wrap: wrap; }
.qb-insight-tiers { justify-content: space-between; column-gap: var(--space-1); }
.qb-insight-detail .overview-tier-bar { display: flex; margin-block: 6px; height: 6px; }
.qb-insight-use { display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap; }
.qb-insight-use__name { min-width: 0; }
.qb-insight-use__bar { flex: 1 1 30px; display: block; height: 4px; border-radius: 999px; background: var(--color-border-subtle); overflow: hidden; }
.qb-insight-use__bar i { display: block; height: 100%; background: currentColor; }
.qb-insight-steps { container: steps / inline-size; grid-column: 1 / -1; }
.qb-step-groups { display: grid; grid-template-columns: minmax(0, 1fr); column-gap: var(--space-4); }
.qb-step-line {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 5.2em 3.7em;
  align-items: baseline;
  gap: var(--space-1);
  padding: 5px var(--space-1);
  border-bottom: 1px solid var(--color-border-default);
}
.qb-step-line > span:not(:first-child) { text-align: right; }
.qb-step-name { display: flex; gap: 6px; }
.qb-step-name > span:first-child { flex: none; min-width: 1.2em; text-align: center; color: var(--color-text-muted); }
.qb-step-head { padding-block: 2px; color: var(--color-text-muted); }
.qb-step-group + .qb-step-group .qb-step-head { display: none; }
.qb-step-line.is-repeated { border-radius: var(--radius-tag); background: var(--color-warning-subtle); color: var(--color-warning); }
.qb-step-line.is-repeated > span:last-child { font-weight: var(--font-weight-semibold); }
@container insights (min-width: 640px) {
  .has-steps.has-context { grid-template-columns: max(17rem, 31%) minmax(0, 1fr); }
  .has-context .qb-insight-steps {
    grid-area: 1 / 2;
    border-inline-start: 1px solid var(--color-border-default);
    padding-inline-start: var(--space-4);
  }
  .has-context .qb-insight-steps:nth-child(3) { grid-row: 1 / span 2; }
}
@container insights (min-width: 920px) {
  .has-steps.is-short { grid-template-columns: 1fr 1fr 1.16fr; }
  .is-short .qb-insight-steps:nth-child(3) { grid-area: 1 / 3; }
}
@container steps (min-width: 634px) {
  .qb-step-groups:has(> :nth-child(2)) { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .qb-step-group + .qb-step-group .qb-step-head { display: grid; }
}
</style>
