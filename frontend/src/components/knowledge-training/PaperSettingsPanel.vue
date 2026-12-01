<script setup lang="ts">
import { ChevronDown, X } from '@lucide/vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppButton from '../design-system/AppButton.vue'
import WrongQuestionBookExport from './WrongQuestionBookExport.vue'
import { computed, ref, useId } from 'vue'
import { RouterLink } from 'vue-router'
import type { TrainingQuestionSourceFilters } from '../../api/training'
import { EMPTY_SOURCE_FILTERS, questionSourceSummary } from '../../features/training/paper-selection-session'
import { useQuestionBankStore } from '../../stores/question-bank'
import { paperFullTitle } from '../question-bank/paper-labels'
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
const sourceFilters = defineModel<TrainingQuestionSourceFilters>('sourceFilters', { required: true })
const maxConsolidationQuestions = defineModel<number | null>('maxConsolidationQuestions', { default: null })
const maxUnmeasuredQuestions = defineModel<number | null>('maxUnmeasuredQuestions', { default: null })
const wrongBookSessionIds = defineModel<number[] | null>('wrongBookSessionIds', { default: null })
const wrongBookJobId = defineModel<number | null>('wrongBookJobId', { default: null })
const wrongBookFormat = defineModel<'pdf' | 'docx'>('wrongBookFormat', { default: 'pdf' })
const includeSourceLabel = defineModel<boolean>('includeSourceLabel', { default: true })
const includeAnswerSpace = defineModel<boolean>('includeAnswerSpace', { default: true })
const filterCurrentNeeds = defineModel<boolean>('filterCurrentNeeds', { default: true })
const questionCountLabel = computed(() => purpose.value === 'handout' && paperMode.value === 'individual' ? '每人题数上限' : '每卷题数')
const hintId = useId()
const namePreviewCount = 4
const namesExpanded = ref(false)
const shownStudents = computed(() => namesExpanded.value ? props.selectedStudents : props.selectedStudents.slice(0, namePreviewCount))
const hiddenCount = computed(() => props.selectedStudents.length - shownStudents.value.length)
const bank = useQuestionBankStore()
const sourceSearch = ref('')
const sourceYears = computed(() => [...new Set([
  ...sourceFilters.value.source_years, ...bank.papers.map(paper => paper.year?.trim() || '').filter(Boolean),
])].sort((a, b) => b.localeCompare(a, 'zh-CN', { numeric: true })))
const sourceTypes = computed(() => [...new Set([
  ...sourceFilters.value.source_exam_types, ...bank.papers.map(paper => paper.exam_type?.trim() || '').filter(Boolean),
])].sort((a, b) => a.localeCompare(b, 'zh-CN')))
const sourceSummary = computed(() => questionSourceSummary(sourceFilters.value))
const visibleSources = computed(() => {
  const { source_years: years, source_exam_types: types, source_paper_ids: ids } = sourceFilters.value
  const selected = new Set(ids)
  const query = sourceSearch.value.trim().toLowerCase()
  const priority = (paper: (typeof bank.papers)[number]) =>
    selected.has(paper.id) ? 0 : paper.curriculum_volume_id === props.volumeId ? 1 : 2
  return bank.papers.filter(paper =>
    (selected.has(paper.id) || ((!years.length || years.includes(paper.year?.trim() ?? ''))
      && (!types.length || types.includes(paper.exam_type?.trim() ?? ''))))
    && (!query || paperFullTitle(paper).toLowerCase().includes(query)),
  ).sort((a, b) => priority(a) - priority(b))
})
function toggleSource<T extends keyof TrainingQuestionSourceFilters>(key: T, value: TrainingQuestionSourceFilters[T][number]) {
  const current: (string | number)[] = sourceFilters.value[key]
  sourceFilters.value = { ...sourceFilters.value, [key]: current.includes(value)
    ? current.filter(item => item !== value)
    : [...current, value] }
}
function onSourceToggle(event: Event) {
  if ((event.currentTarget as HTMLDetailsElement).open) void bank.loadPapers()
}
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
          <p v-if="paperMode === 'shared'" class="paper-note">按成员的共同需要选题。要按失分点配题，可前往<RouterLink to="/question-assembly">班级组卷</RouterLink>。</p>

          <div class="paper-settings-grid">
            <label>
              {{ questionCountLabel }}
              <input v-model.number="questionCount" class="app-input" :aria-label="questionCountLabel" :aria-describedby="`${hintId}-count`"
                type="number" :min="purpose === 'training' ? 8 : 1" :max="purpose === 'training' ? 12 : undefined" step="1">
              <small :id="`${hintId}-count`">{{ purpose === 'training' ? '8–12 题' : '至少 1 题' }}</small>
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
                    class="app-input" aria-label="新练习最多" :aria-describedby="`${hintId}-composition`" type="number" min="0" :max="questionCount" step="1" placeholder="随总题量">
                  <span class="paper-unit">道</span>
                </label>
                <label>
                  <span>巩固题最多</span>
                  <input :value="maxConsolidationQuestions ?? ''" @input="maxConsolidationQuestions = optionalQuestionLimit($event)"
                    class="app-input" aria-label="巩固题最多" :aria-describedby="`${hintId}-composition`" type="number" min="0" :max="questionCount" step="1" placeholder="随总题量">
                  <span class="paper-unit">道</span>
                </label>
              </template>
            </div>
            <p v-if="paperMode === 'individual'" :id="`${hintId}-composition`" class="paper-note">
              新练习和巩固题留空时随总题量，填 0 跳过该类。同一{{ targetLabel }}上限对三类题合计生效。
            </p>
          </section>

          <div class="paper-disclosures">
            <details class="paper-disclosure">
              <summary>
                <span>选题细则</span>
                <span class="paper-disclosure-value">解答题 ≤ {{ maxWrittenQuestions }} 道</span>
                <ChevronDown :size="16" aria-hidden="true" />
              </summary>
              <div class="paper-disclosure-content">
                <div class="paper-number-rows">
                  <label v-if="purpose === 'training'">
                    <span>同一{{ targetLabel }}最多</span>
                    <input v-model.number="maxQuestionsPerSkill" class="app-input" :aria-label="`同一${targetLabel}最多`" type="number" min="1" :max="questionCount" step="1">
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
                </div>
                <p :id="`${hintId}-recent`" class="paper-note">{{ purpose === 'handout'
                  ? '只排除考试原题，可复用历史训练题。填 0 不排除。'
                  : '排除近期考试与训练原题。填 0 不排除。' }}</p>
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
                  <p class="paper-note">每项可多选，留空为不限。已选的各项条件须由同一份试卷同时满足。</p>
                  <AppButton v-if="sourceSummary" size="small" variant="ghost" @click="sourceFilters = { ...EMPTY_SOURCE_FILTERS }">清除来源筛选</AppButton>
                </div>
                <p v-if="bank.papersState === 'loading'" class="paper-note" role="status">正在读取题库试卷…</p>
                <p v-else-if="bank.papersState === 'error'" class="paper-note" role="status">题库试卷暂时无法读取。<AppButton size="small" variant="ghost" @click="bank.loadPapers()">重试</AppButton></p>
                <template v-else-if="bank.papersState === 'ready'">
                  <fieldset v-if="sourceYears.length">
                    <legend>题库登记年份</legend>
                    <div class="paper-source-options">
                      <label v-for="year in sourceYears" :key="year"><input type="checkbox" :checked="sourceFilters.source_years.includes(year)" @change="toggleSource('source_years', year)">{{ year }}</label>
                    </div>
                  </fieldset>
                  <fieldset v-if="sourceTypes.length">
                    <legend>试卷类型</legend>
                    <div class="paper-source-options">
                      <label v-for="kind in sourceTypes" :key="kind"><input type="checkbox" :checked="sourceFilters.source_exam_types.includes(kind)" @change="toggleSource('source_exam_types', kind)">{{ kind }}</label>
                    </div>
                  </fieldset>
                  <fieldset>
                    <legend>指定试卷</legend>
                    <label class="paper-source-search">搜索试卷名称<input v-model="sourceSearch" type="search" class="app-input"></label>
                    <div v-if="visibleSources.length" class="paper-source-list">
                      <label v-for="paper in visibleSources" :key="paper.id"><input type="checkbox" :checked="sourceFilters.source_paper_ids.includes(paper.id)" @change="toggleSource('source_paper_ids', paper.id)"><span>{{ paperFullTitle(paper) }}</span></label>
                    </div>
                    <p v-else class="paper-note">没有符合条件的试卷。</p>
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
      <AppButton variant="primary" block data-testid="go-paper" :disabled="!valid || generating" @click="emit('goPaper')">
        {{ generating ? '正在生成…' : purpose === 'handout' ? '生成讲义草稿' : '生成训练卷草稿' }}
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
.paper-source-options label,
.paper-source-list label {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  padding-block: var(--space-2);
  cursor: pointer;
}
.paper-source-fields input[type="checkbox"] { flex: none; accent-color: var(--color-accent); }
.paper-source-search {
  display: grid;
  gap: var(--space-1);
  margin-block: var(--space-2);
  color: var(--color-text-secondary);
}
.paper-source-list {
  max-height: 12rem;
  overflow-y: auto;
  overflow-wrap: anywhere;
  padding-inline: var(--space-1);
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
