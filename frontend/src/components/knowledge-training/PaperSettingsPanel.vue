<script setup lang="ts">
import { ChevronDown, X } from '@lucide/vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppButton from '../design-system/AppButton.vue'
import WrongQuestionBookExport from './WrongQuestionBookExport.vue'
import { computed, ref, useId, watch } from 'vue'
import { useResizeObserver } from '@vueuse/core'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import StatePanel from '../design-system/StatePanel.vue'
import { RouterLink } from 'vue-router'
import type { LossStepMatching, TrainingQuestionSourceFilters } from '../../api/training'
import { DEFAULT_RECENT_HANDOUT_DAYS, EMPTY_SOURCE_FILTERS, questionSourceSummary, TRAINING_PRESETS, TRAINING_QUESTION_COUNT_MIN, TRAINING_QUESTION_COUNT_MAX } from '../../features/training/paper-selection-session'
import { useQuestionBankStore } from '../../stores/question-bank'
const props = defineProps<{ studentIds: string[]; selectedStudents: { id: string; name: string }[]; summary: string; volumeId: string; scopeKeys: string[]; valid: boolean; blockedReason?: string; generating?: boolean; targetKind?: 'skill' | 'type' | 'knowledge' | 'mixed' }>()
const targetLabel = computed(() => (props.targetKind === 'type' ? '题型' : props.targetKind === 'knowledge' ? '知识点' : props.targetKind === 'mixed' ? '训练目标' : '关键步骤'))
const emit = defineEmits<{ goPaper: []; 'remove-student': [id: string] }>()
const purpose = defineModel<'training' | 'handout' | 'wrong_book'>('purpose', { default: 'training' })
const paperMode = defineModel<'individual' | 'shared'>('paperMode', { default: 'individual' })
const questionCount = defineModel<number>('questionCount', { required: true })
const difficultyMax = defineModel<number>('difficultyMax', { required: true })
const maxQuestionsPerSkill = defineModel<number>('maxQuestionsPerSkill', { default: 1 })
const maxWrittenQuestions = defineModel<number>('maxWrittenQuestions', { default: 2 })
const recentActivityCount = defineModel<number>('recentActivityCount', { default: 3 })
const recentHandoutDays = defineModel<number>('recentHandoutDays', { default: DEFAULT_RECENT_HANDOUT_DAYS })
const sourceFilters = defineModel<TrainingQuestionSourceFilters>('sourceFilters', { required: true })
const maxConsolidationQuestions = defineModel<number | null>('maxConsolidationQuestions', { default: null })
const maxUnmeasuredQuestions = defineModel<number | null>('maxUnmeasuredQuestions', { default: null })
const lossStepMatching = defineModel<LossStepMatching>('lossStepMatching', { required: true })
const wrongBookSessionIds = defineModel<number[] | null>('wrongBookSessionIds', { default: null })
const wrongBookJobId = defineModel<number | null>('wrongBookJobId', { default: null })
const wrongBookFormat = defineModel<'pdf' | 'docx'>('wrongBookFormat', { default: 'docx' })
const includeSourceLabel = defineModel<boolean>('includeSourceLabel', { default: true })
const includeAnswerSpace = defineModel<boolean>('includeAnswerSpace', { default: true })
const filterCurrentNeeds = defineModel<boolean>('filterCurrentNeeds', { default: true })
const questionCountLabel = computed(() => purpose.value === 'handout' && paperMode.value === 'individual' ? '每人题数上限' : '每卷题数')
const activePreset = computed(() => TRAINING_PRESETS.find(preset =>
  preset.questionCount === questionCount.value && preset.difficultyMax === difficultyMax.value
  && preset.maxWrittenQuestions === maxWrittenQuestions.value
  && preset.maxUnmeasuredQuestions === (maxUnmeasuredQuestions.value ?? 0)
  && preset.maxConsolidationQuestions === (maxConsolidationQuestions.value ?? 0)))

function applyPreset(preset: (typeof TRAINING_PRESETS)[number]) {
  questionCount.value = preset.questionCount
  difficultyMax.value = preset.difficultyMax
  maxWrittenQuestions.value = preset.maxWrittenQuestions
  maxUnmeasuredQuestions.value = preset.maxUnmeasuredQuestions
  maxConsolidationQuestions.value = preset.maxConsolidationQuestions
  maxQuestionsPerSkill.value = Math.min(maxQuestionsPerSkill.value, preset.questionCount)
}

const hintId = useId()
const namePreviewCount = 4
const namesExpanded = ref(false)
const shownStudents = computed(() => namesExpanded.value ? props.selectedStudents : props.selectedStudents.slice(0, namePreviewCount))
const hiddenCount = computed(() => props.selectedStudents.length - shownStudents.value.length)
const bank = useQuestionBankStore()
const sourceYears = computed(() => [...new Set([
  ...sourceFilters.value.source_years, ...bank.papers.map(paper => paper.year?.trim() || '').filter(Boolean),
])].sort((a, b) => b.localeCompare(a, 'zh-CN', { numeric: true })))
const sourceTypes = computed(() => [...new Set([
  ...sourceFilters.value.source_exam_types, ...bank.papers.map(paper => paper.exam_type?.trim() || '').filter(Boolean),
])].sort((a, b) => a.localeCompare(b, 'zh-CN')))
const sourceSummary = computed(() => questionSourceSummary(sourceFilters.value))
const clearedSources = ref<TrainingQuestionSourceFilters | null>(null)
watch(purpose, () => { clearedSources.value = null })
function clearSources() {
  clearedSources.value = sourceFilters.value
  sourceFilters.value = { ...EMPTY_SOURCE_FILTERS }
}
function restoreSources() {
  if (clearedSources.value) sourceFilters.value = clearedSources.value
  clearedSources.value = null
}
function toggleSource(key: 'source_years' | 'source_exam_types', value: string) {
  clearedSources.value = null
  const current = sourceFilters.value[key]
  sourceFilters.value = { ...sourceFilters.value, [key]: current.includes(value)
    ? current.filter(item => item !== value)
    : [...current, value] }
}
function onSourceToggle(event: Event) {
  if ((event.currentTarget as HTMLDetailsElement).open) void bank.loadPapers()
  revealOptions(event)
}
const expandedOptions = ref<HTMLDetailsElement | null>(null)
function revealOptions(event: Event) {
  const section = event.currentTarget as HTMLDetailsElement
  expandedOptions.value = section.open ? section : null
}
watch(purpose, () => { expandedOptions.value = null })
useResizeObserver(expandedOptions, () => {
  const section = expandedOptions.value
  const pane = section?.closest('.paper-sheet-body')
  if (!section?.open || !pane) return
  const rect = section.getBoundingClientRect()
  const bounds = pane.getBoundingClientRect()
  // 只跟随当前面板内的展开过程，标题滚出视野后不再移动。
  if (rect.top < bounds.top || rect.top >= bounds.bottom) return
  pane.scrollTop += Math.max(0, Math.min(rect.bottom - bounds.bottom, rect.top - bounds.top))
})
function optionalQuestionLimit(event: Event): number | null {
  const input = event.currentTarget as HTMLInputElement
  return input.value === '' ? null : input.valueAsNumber
}
</script>
<template>
  <section class="practice-box paper-sheet" aria-label="出卷设置">
    <header class="paper-sheet-head">
      <h2>出卷设置</h2>
      <span>已选 {{ studentIds.length }} 人</span>
    </header>
    <div class="paper-sheet-body">
      <div class="paper-selected-students">
        <TransitionGroup name="fx-disclosure" tag="div" class="app-selected-strip paper-name-chips">
          <span v-for="student in shownStudents" :key="student.id" class="paper-name-chip">
            {{ student.name }}
            <AppIconButton size="compact" type="button" :label="`移除${student.name}`" @click="emit('remove-student', student.id)">
              <X :size="16" aria-hidden="true" />
            </AppIconButton>
          </span>
        </TransitionGroup>
        <AppButton v-if="selectedStudents.length > namePreviewCount" size="small" variant="ghost"
          :aria-expanded="namesExpanded" @click="namesExpanded = !namesExpanded">
          {{ namesExpanded ? '收起名单' : `另有 ${hiddenCount} 人` }}
        </AppButton>
      </div>

      <div class="paper-range"><slot name="range" /></div>

      <div class="paper-options">
        <div class="paper-choice">
          <span class="paper-caption">用途</span>
          <div class="app-segmented" role="group" aria-label="出卷用途">
            <button type="button" :aria-pressed="purpose === 'training'" @click="purpose = 'training'">训练卷</button>
            <button type="button" :aria-pressed="purpose === 'handout'" @click="purpose = 'handout'">讲义</button>
            <button type="button" :aria-pressed="purpose === 'wrong_book'" @click="purpose = 'wrong_book'">错题本</button>
          </div>
        </div>
        <p class="paper-note">{{ purpose === 'training'
          ? '回收批改后更新掌握度。批改调用模型并产生费用，需另行确认。'
          : purpose === 'handout'
            ? '只打印，末尾附答案解析。不回收、不更新掌握度。'
            : '每人一份，附答案解析，直接导出。多人下载按班级分文件夹。' }}</p>

        <WrongQuestionBookExport v-if="purpose === 'wrong_book'" :student-ids="studentIds" :volume-id="volumeId" :scope-keys="scopeKeys" :valid="valid" :blocked-reason="blockedReason" v-model:format="wrongBookFormat" v-model:job-id="wrongBookJobId" v-model:session-ids="wrongBookSessionIds" v-model:include-source-label="includeSourceLabel" v-model:include-answer-space="includeAnswerSpace" v-model:filter-current-needs="filterCurrentNeeds" />
        <template v-else>
          <div class="paper-choice">
            <span class="paper-caption">方式</span>
            <div class="app-segmented" role="group" aria-label="出卷方式">
              <button type="button" :aria-pressed="paperMode === 'individual'" @click="paperMode = 'individual'">一人一卷</button>
              <button type="button" :aria-pressed="paperMode === 'shared'" @click="paperMode = 'shared'">多人同卷</button>
            </div>
          </div>
          <p v-if="paperMode === 'shared'" class="paper-note">同卷优先照顾成员各自的失分题型。手动选题可前往<RouterLink to="/question-assembly?mode=assistant">班级组卷</RouterLink>。</p>

          <template v-if="purpose === 'handout' && paperMode === 'individual'">
            <div class="paper-choice paper-loss-step-choice">
              <span class="paper-caption">失分步骤</span>
              <div class="app-segmented" role="group" aria-label="失分步骤匹配" :aria-describedby="hintId + '-loss-step'">
                <button type="button" :aria-pressed="lossStepMatching === 'preferred'" @click="lossStepMatching = 'preferred'">优先匹配</button>
                <button type="button" :aria-pressed="lossStepMatching === 'required'" @click="lossStepMatching = 'required'">必须匹配</button>
              </div>
            </div>
            <p :id="hintId + '-loss-step'" class="paper-note">{{ lossStepMatching === 'preferred'
              ? '同题型中先选能练到失分步骤的题，其次选同一知识点的题。'
              : '有明确失分任务时，只选能练到该任务的题。' }}</p>
          </template>

          <div v-if="purpose === 'training' && paperMode === 'individual'" class="app-segmented paper-presets"
            role="group" aria-label="教学预设">
            <button v-for="preset in TRAINING_PRESETS" :key="preset.label" type="button"
              :aria-pressed="activePreset === preset" @click="applyPreset(preset)">{{ preset.label }}</button>
          </div>

          <div class="paper-settings-grid">
            <label>
              {{ questionCountLabel }}
              <input v-model.number="questionCount" class="app-input" :aria-label="questionCountLabel" :aria-describedby="`${hintId}-count`"
                type="number" :min="purpose === 'training' ? TRAINING_QUESTION_COUNT_MIN : 1" :max="purpose === 'training' ? TRAINING_QUESTION_COUNT_MAX : undefined" step="1">
              <small :id="`${hintId}-count`">{{ purpose === 'training' ? '4–12 题' : '至少 1 题' }}</small>
            </label>
            <label>
              难度上限
              <input v-model.number="difficultyMax" class="app-input" aria-label="难度上限" :aria-describedby="`${hintId}-difficulty`" type="number" min="1" max="10" step="1">
              <small :id="`${hintId}-difficulty`">1–10 级</small>
            </label>
          </div>

          <section v-if="purpose === 'handout'" class="paper-composition">
            <h3>{{ paperMode === 'individual' ? '题量结构' : '选题上限' }}</h3>
            <div class="paper-number-rows">
              <label>
                <span>同一{{ targetLabel }}最多</span>
                <input v-model.number="maxQuestionsPerSkill" class="app-input" :aria-label="`同一${targetLabel}最多`" type="number" min="1" :max="questionCount" step="1">
                <span class="paper-unit">道</span>
              </label>
              <template v-if="paperMode === 'individual'">
                <label>
                  <span>新练习最多</span>
                  <input :value="maxUnmeasuredQuestions ?? ''" @input="maxUnmeasuredQuestions = optionalQuestionLimit($event)"
                    class="app-input" aria-label="新练习最多" :aria-describedby="`${hintId}-composition`" type="number" min="0" :max="questionCount" step="1" placeholder="不限">
                  <span class="paper-unit">道</span>
                </label>
                <label>
                  <span>巩固题最多</span>
                  <input :value="maxConsolidationQuestions ?? ''" @input="maxConsolidationQuestions = optionalQuestionLimit($event)"
                    class="app-input" aria-label="巩固题最多" :aria-describedby="`${hintId}-composition`" type="number" min="0" :max="questionCount" step="1" placeholder="不限">
                  <span class="paper-unit">道</span>
                </label>
              </template>
            </div>
            <p v-if="paperMode === 'individual'" :id="`${hintId}-composition`" class="paper-note">
              默认留空，该类题数不单独设限。填 0 表示不安排该类题。三类题共用总题数和同一{{ targetLabel }}上限。
            </p>
          </section>

          <div class="paper-disclosures">
            <details class="paper-disclosure" @toggle="revealOptions">
              <summary>
                <span>选题细则</span>
                <span class="paper-disclosure-value">解答题 ≤ {{ maxWrittenQuestions }} 道</span>
                <ChevronDown :size="16" aria-hidden="true" />
              </summary>
              <div class="paper-disclosure-content">
                <div class="paper-number-rows">
                  <label v-if="purpose === 'training'">
                    <span>同一{{ targetLabel }}最多</span>
                    <input :value="maxQuestionsPerSkill || ''" class="app-input" :aria-label="`同一${targetLabel}最多`" type="number"
                      min="1" :max="questionCount" step="1" :placeholder="paperMode === 'shared' ? '1' : '自动'"
                      @input="maxQuestionsPerSkill = optionalQuestionLimit($event) ?? 0">
                    <span class="paper-unit">道</span>
                  </label>
                  <label v-if="purpose === 'training' && paperMode === 'individual'">
                    <span>未测新题最多</span>
                    <input :value="maxUnmeasuredQuestions ?? 0" @input="maxUnmeasuredQuestions = optionalQuestionLimit($event) ?? 0" class="app-input" aria-label="未测新题最多" :aria-describedby="`${hintId}-training-composition`" type="number" min="0" :max="questionCount" step="1">
                    <span class="paper-unit">道</span>
                  </label>
                  <label v-if="purpose === 'training' && paperMode === 'individual'">
                    <span>巩固题最多</span>
                    <input :value="maxConsolidationQuestions ?? 0" @input="maxConsolidationQuestions = optionalQuestionLimit($event) ?? 0" class="app-input" aria-label="巩固题最多" :aria-describedby="`${hintId}-training-composition`" type="number" min="0" :max="questionCount" step="1">
                    <span class="paper-unit">道</span>
                  </label>
                  <label>
                    <span>解答题最多</span>
                    <input v-model.number="maxWrittenQuestions" class="app-input" aria-label="解答题最多" type="number" min="0" :max="questionCount" step="1">
                    <span class="paper-unit">道</span>
                  </label>
                  <label>
                    <span>近期原题排除次数</span>
                    <input v-model.number="recentActivityCount" class="app-input" aria-label="近期原题排除次数" :aria-describedby="`${hintId}-recent`" type="number" min="0" step="1">
                    <span class="paper-unit">次</span>
                  </label>
                  <label>
                    <span>近期已导出讲义排除天数</span>
                    <input v-model.number="recentHandoutDays" class="app-input" aria-label="近期已导出讲义排除天数"
                      :aria-describedby="`${hintId}-recent-handout`" type="number" min="0" step="1">
                    <span class="paper-unit">天</span>
                  </label>
                </div>
                <p v-if="purpose === 'training' && paperMode === 'individual'" :id="`${hintId}-training-composition`" class="paper-note">
                  同一目标留空时，按个人失分目标数安排 1–3 道。两类补充题都填 0 时只安排补弱。给优生拔高时，可增加巩固题名额，并按需提高难度和解答题上限。
                </p>
                <p :id="`${hintId}-recent`" class="paper-note">{{ purpose === 'handout'
                  ? '只排除考试原题，可复用历史训练题。填 0 不排除。'
                  : '排除近期考试与训练原题。填 0 不排除。' }}</p>
                <p :id="`${hintId}-recent-handout`" class="paper-note">按讲义成功导出的时间计算。填 0 可复用讲义原题。</p>
              </div>
            </details>

            <details class="paper-disclosure" @toggle="onSourceToggle">
              <summary>
                <span>题目来源</span>
                <span class="paper-disclosure-value" :class="{ 'is-filtered': sourceSummary }">{{ sourceSummary || '不限' }}</span>
                <ChevronDown :size="16" aria-hidden="true" />
              </summary>
              <div class="paper-disclosure-content paper-source-fields">
                <div class="paper-source-tools">
                  <p class="paper-note">年份和试卷类型都可多选，留空为不限。两项都选时，同一份来源卷须同时满足。</p>
                  <AppButton v-if="sourceSummary" size="small" variant="ghost" @click="clearSources">清除来源筛选</AppButton>
                  <AppButton v-else-if="clearedSources" size="small" variant="ghost" @click="restoreSources">撤销清除</AppButton>
                </div>
                <StatePanel v-if="bank.papersState === 'loading'" kind="loading" compact title="正在读取题库试卷…" />
                <StatePanel v-else-if="bank.papersState === 'error'" kind="error" compact title="题库试卷暂时无法读取" retry-label="重试" @retry="bank.loadPapers()" />
                <template v-else-if="bank.papersState === 'ready'">
                  <StatePanel v-if="!sourceYears.length && !sourceTypes.length" kind="empty" compact title="题库未登记年份或试卷类型" description="可继续按不限来源选题。" />
                  <fieldset v-if="sourceYears.length">
                    <legend>题库登记年份</legend>
                    <div class="paper-source-options">
                      <TCheckbox v-for="year in sourceYears" :key="year" :checked="sourceFilters.source_years.includes(year)" @change="toggleSource('source_years', year)">{{ year }}</TCheckbox>
                    </div>
                  </fieldset>
                  <fieldset v-if="sourceTypes.length">
                    <legend>试卷类型</legend>
                    <div class="paper-source-options">
                      <TCheckbox v-for="kind in sourceTypes" :key="kind" :checked="sourceFilters.source_exam_types.includes(kind)" @change="toggleSource('source_exam_types', kind)">{{ kind }}</TCheckbox>
                    </div>
                  </fieldset>
                </template>
              </div>
            </details>
          </div>
        </template>
      </div>
    </div>
    <footer v-if="purpose !== 'wrong_book'" class="paper-sheet-foot">
      <p :class="valid ? 'paper-foot-summary' : 'paper-blocked'" role="status">{{ valid ? summary : blockedReason }}</p>
      <AppButton variant="primary" block data-testid="go-paper" :disabled="!valid" :loading="generating"
        loading-label="正在生成草稿" @click="emit('goPaper')">
        {{ purpose === 'handout' ? '生成讲义草稿' : '生成训练卷草稿' }}
      </AppButton>
    </footer>
  </section>
</template>
<style scoped>
.paper-sheet-head,
.paper-sheet-foot {
  flex: none;
  padding: var(--space-3) var(--space-4);
}
.paper-sheet-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--space-2);
  border-bottom: 1px solid var(--color-border-subtle);
}
.paper-sheet-head h2 {
  margin: 0;
  font-size: var(--font-size-body);
  font-weight: var(--font-weight-semibold);
}
.paper-sheet-head span {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}
.paper-sheet-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  scroll-padding-block: var(--space-2);
  padding: var(--space-2) var(--space-4);
}
.paper-selected-students {
  display: flex;
  align-items: center;
  gap: var(--space-1);
}
.paper-name-chips { flex: 1; }
.paper-selected-students > .app-button { flex: none; }

.paper-name-chip {
  max-width: 100%;
  overflow-wrap: anywhere;
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
  min-height: var(--space-6);
  padding-inline-start: var(--space-2);
  background: var(--color-bg-subtle);
  border-radius: var(--radius-tag);
  font-size: var(--font-size-caption);
}
.paper-range {
  padding-bottom: var(--space-2);
  border-bottom: 1px solid var(--color-border-subtle);
}
.paper-options {
  display: grid;
  gap: var(--space-2);
  padding-top: var(--space-3);
}
.paper-choice {
  display: grid;
  grid-template-columns: var(--space-8) minmax(0, 1fr);
  align-items: center;
  gap: var(--space-2);
}
.paper-loss-step-choice { grid-template-columns: max-content minmax(0, 1fr); }
.paper-caption,
.paper-settings-grid label {
  font-size: var(--font-size-dense);
  color: var(--color-text-primary);
}
.paper-choice .app-segmented {
  display: flex;
  min-width: 0;
}
.paper-choice button {
  flex: 1;
  padding-inline: var(--space-2);
}
.paper-note {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--line-height-body);
}
.paper-note a { color: var(--color-accent); }
.paper-presets { flex-wrap: wrap; }

.paper-settings-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--space-3);
  margin-top: var(--space-1);
}
.paper-settings-grid label {
  display: grid;
  gap: var(--space-1);
}
.paper-settings-grid small,
.paper-unit {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}
.paper-settings-grid input,
.paper-number-rows input {
  --app-control-height: var(--control-height-small);
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
  max-width: 100%;
  text-align: center;
  font-variant-numeric: tabular-nums;
}
.paper-composition {
  display: grid;
  gap: var(--space-2);
  border-top: 1px solid var(--color-border-subtle);
  margin-top: var(--space-1);
  padding-top: var(--space-2);
}
.paper-composition h3 {
  margin: 0;
  font-size: var(--font-size-dense);
  font-weight: var(--font-weight-semibold);
}
.paper-number-rows {
  display: grid;
  gap: var(--space-1);
}
.paper-number-rows label {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 6rem 1em;
  align-items: center;
  gap: var(--space-2);
  font-size: var(--font-size-dense);
}
.paper-disclosures,
.paper-disclosure + .paper-disclosure {
  border-block-start: 1px solid var(--color-border-subtle);
}
.paper-disclosure > summary {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: var(--space-2);
  min-height: var(--control-height-default);
  border-radius: var(--radius-control);
  padding: var(--space-1) var(--space-2);
  list-style: none;
  cursor: pointer;
  font-size: var(--font-size-dense);
  font-weight: var(--font-weight-semibold);
}
.paper-disclosure > summary::-webkit-details-marker { display: none; }
.paper-disclosure > summary > svg { color: var(--color-text-secondary); }
.paper-disclosure > summary:hover { background: var(--color-bg-subtle); }
.paper-disclosure[open] > summary { background: var(--color-bg-subtle); }
.paper-disclosure[open] > summary > svg { transform: rotate(180deg); }
.paper-disclosure-value {
  text-align: end;
  overflow-wrap: anywhere;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-regular);
}
.paper-disclosure-value.is-filtered { color: var(--color-accent); }
.paper-disclosure-content {
  display: grid;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-2) var(--space-3);
}
.paper-source-tools {
  display: flex;
  align-items: start;
  gap: var(--space-2);
}
.paper-source-tools > .app-button { flex: none; }

.paper-source-fields fieldset {
  border: 0;
  margin: 0;
  padding: 0;
  min-width: 0;
  font-size: var(--font-size-dense);
}
.paper-source-fields legend { padding: 0; font-weight: var(--font-weight-semibold); }
.paper-source-options { display: flex; flex-wrap: wrap; gap: 0 var(--space-3); }
.paper-source-options label {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  padding-block: var(--space-2);
  cursor: pointer;
}
.paper-sheet-foot {
  border-top: 1px solid var(--color-border-default);
  background: var(--color-bg-surface);
}
.paper-foot-summary,
.paper-blocked {
  margin: 0 0 var(--space-2);
  font-size: var(--font-size-caption);
}
.paper-foot-summary { color: var(--color-text-secondary); }
.paper-blocked { color: var(--color-warning); }
</style>
