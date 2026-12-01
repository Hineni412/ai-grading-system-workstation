<script setup lang="ts">
import { computed, watch } from 'vue'
import { knowledgeLeafLabel, type QuestionBankListItem } from '../../api/question-bank'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useMasteryOverviewStore } from '../../stores/mastery-overview'
import { buildQuestionInsight } from './question-insights'
import '../../styles/knowledge-overview.css'

const props = withDefaults(defineProps<{
  question: QuestionBankListItem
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
const showSummary = computed(() => props.mode !== 'detail'
  && (showExamItem.value || showTypeItem.value || showStepsItem.value || showFrequencyItem.value))
const showDetail = computed(() => props.mode !== 'summary'
  && (insight.value.exam.rows.length > 0 || hasTypeDetails.value || insight.value.steps.rows.length > 0))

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
        <span class="qb-insight-k">本校</span>
        <span v-if="insight.exam.state === 'loading'" class="qb-insight-mute">读取中…</span>
        <span v-else-if="insight.exam.state === 'unavailable'" class="qb-insight-mute">暂不可用</span>
        <template v-else>
          <span>考过 {{ insight.exam.rows.length }} 次</span>
          <template v-if="examRate !== null">
            <span>{{ insight.exam.rows.length > 1 ? '最低得分率' : '得分率' }}</span>
            <strong class="qb-insight-v" :class="tone(examRate)">{{ pct(examRate) }}</strong>
          </template>
        </template>
      </span>
      <span v-if="showTypeItem" class="qb-insight-item" :title="TIPS.type">
        <span class="qb-insight-k">题型掌握</span>
        <span v-if="insight.type.state === 'loading'" class="qb-insight-mute">读取中…</span>
        <span v-else-if="insight.type.state === 'unavailable'" class="qb-insight-mute">暂不可用</span>
        <template v-else>
          <strong v-if="insight.type.mastery !== null" class="qb-insight-v" :class="tone(insight.type.mastery)">{{ pct(insight.type.mastery) }}</strong>
          <span v-if="insight.type.evidenced" class="qb-insight-mute">需关注 {{ insight.type.need }}/{{ insight.type.evidenced }}</span>
          <span v-if="insight.type.evidenced && insight.type.distribution" class="overview-tier-bar qb-insight-bar" aria-hidden="true">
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
      <span v-if="insight.frequency" class="qb-insight-item" :title="TIPS.frequency">
        <span class="qb-insight-k">考频</span>
        期末 <strong class="qb-insight-freq" :class="{ 'qb-insight-mute': insight.frequency.final === null }">{{ pct(insight.frequency.final) }}</strong>
        期中 <strong class="qb-insight-freq" :class="{ 'qb-insight-mute': insight.frequency.midterm === null }">{{ pct(insight.frequency.midterm) }}</strong>
      </span>
    </p>
    <div v-if="showDetail" class="qb-insight-detail">
      <section v-if="insight.exam.rows.length" :title="TIPS.exam">
        <h4>本校作答</h4>
        <p v-for="row in insight.exam.rows" :key="`${row.session}|${row.label}`" class="qb-insight-use">
          <span class="qb-insight-use__name">{{ row.session }} · 第 {{ row.label }} 题</span>
          <template v-if="row.rate !== null">
            <strong class="qb-insight-v" :class="tone(row.rate)">{{ pct(row.rate) }}</strong>
            <i class="qb-insight-use__bar" aria-hidden="true"><i :class="tone(row.rate)" :style="{ width: `${row.rate * 100}%` }" /></i>
          </template>
        </p>
      </section>
      <section v-if="hasTypeDetails" :title="TIPS.type">
        <h4>本题型学情<template v-if="insight.type.name"> · {{ knowledgeLeafLabel(insight.type.name).replace(/^题型[·：:]\s*/, '') }}</template></h4>
        <p v-if="insight.type.mastery !== null"><strong class="qb-insight-v" :class="tone(insight.type.mastery)">掌握度 {{ pct(insight.type.mastery) }}</strong></p>
        <template v-if="insight.type.evidenced && insight.type.distribution">
          <span class="overview-tier-bar" aria-hidden="true">
            <i class="is-weak" :style="{ width: tierWidth(insight.type.distribution.weak) }" />
            <i class="is-unsteady" :style="{ width: tierWidth(insight.type.distribution.unsteady) }" />
            <i class="is-stable" :style="{ width: tierWidth(insight.type.distribution.stable) }" />
            <i class="is-insufficient" :style="{ width: tierWidth(insight.type.distribution.insufficient) }" />
          </span>
          <p class="qb-insight-mute">明显薄弱 {{ insight.type.distribution.weak }} · 还不稳 {{ insight.type.distribution.unsteady }} · 较稳定 {{ insight.type.distribution.stable }} · 证据不足 {{ insight.type.distribution.insufficient }}</p>
        </template>
      </section>
      <section v-if="insight.steps.rows.length" :title="TIPS.steps">
        <h4>关键步骤失分</h4>
        <p v-for="row in insight.steps.rows.slice(0, 3)" :key="row.key" class="qb-insight-use">
          <span class="qb-insight-use__name">{{ row.name }}</span>
          <span>独立失分 {{ row.independent }}/{{ row.observed }} · 反复 {{ row.repeated }} 人</span>
          <em v-if="row.common" class="qb-insight-badge">共性</em>
        </p>
      </section>
    </div>
  </div>
</template>

<style scoped>
.qb-insights { display: grid; gap: var(--space-2); min-width: 0; }
.qb-insight-line { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; margin: 7px 0 0; padding-top: 7px; border-top: 1px solid var(--color-border-subtle); font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.qb-insight-item { display: inline-flex; align-items: center; gap: 4px; min-width: 0; }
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
.qb-insight-detail {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr));
  gap: var(--space-3);
  padding: var(--space-2) var(--space-3);
  border-radius: var(--radius-panel);
  background: var(--color-bg-subtle);
  font-size: var(--font-size-caption);
  color: var(--color-text-secondary);
}
.qb-insight-detail h4 { margin: 0 0 var(--space-1); font-size: var(--font-size-caption); font-weight: var(--font-weight-semibold); color: var(--color-text-primary); overflow-wrap: anywhere; }
.qb-insight-detail p { margin: 3px 0; }
.qb-insight-use { display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap; }
.qb-insight-use__name { min-width: 0; }
.qb-insight-use__bar { flex: 1 1 30px; display: block; height: 4px; border-radius: 999px; background: var(--color-border-subtle); overflow: hidden; }
.qb-insight-use__bar i { display: block; height: 100%; background: currentColor; }
</style>
