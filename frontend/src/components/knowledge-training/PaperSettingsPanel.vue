<script setup lang="ts">
import { X } from '@lucide/vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppButton from '../design-system/AppButton.vue'
import WrongQuestionBookExport from './WrongQuestionBookExport.vue'
import { computed, ref } from 'vue'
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
const namesExpanded = ref(false)
const shownStudents = computed(() => namesExpanded.value ? props.selectedStudents : props.selectedStudents.slice(0, 8))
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
  <section class="practice-box paper-sheet" aria-label="出卷单">
    <div class="paper-sheet-body">
      <div class="paper-block">
        <div class="paper-block-title"><span class="paper-block-no">1</span>学生 · 已选 {{ studentIds.length }} 人</div>
        <div v-if="selectedStudents.length" class="paper-name-chips">
          <span v-for="student in shownStudents" :key="student.id" class="paper-name-chip">{{ student.name }}<AppIconButton size="compact" type="button" :label="`移除${student.name}`" @click="emit('remove-student', student.id)"><X :size="16" aria-hidden="true" /></AppIconButton></span>
          <button v-if="hiddenCount > 0" type="button" class="paper-chip-toggle" @click="namesExpanded = true">+{{ hiddenCount }} 人</button>
          <button v-if="namesExpanded && selectedStudents.length > 8" type="button" class="paper-chip-toggle" @click="namesExpanded = false">收起</button>
        </div>
        <p v-else class="paper-block-empty">从左侧名单勾选学生。</p>
      </div>
      <div class="paper-block"><slot name="range" /></div>
      <div class="paper-block">
        <div class="paper-block-title"><span class="paper-block-no">3</span>用途与方式</div>
        <span class="paper-caption">用途</span>
        <div class="app-segmented paper-purpose" aria-label="出卷用途"><button type="button" :class="{ 'is-active': purpose === 'training' }" :aria-pressed="purpose === 'training'" @click="purpose = 'training'">训练卷</button><button type="button" :class="{ 'is-active': purpose === 'handout' }" :aria-pressed="purpose === 'handout'" @click="purpose = 'handout'">讲义</button><button type="button" :class="{ 'is-active': purpose === 'wrong_book' }" :aria-pressed="purpose === 'wrong_book'" @click="purpose = 'wrong_book'">错题本</button></div>
        <p class="paper-purpose-note">{{ purpose === 'training' ? '回收批改，更新掌握度。批改调用模型、产生费用，批改前另行确认。' : purpose === 'handout' ? '只打印，答案解析在末尾；不回收、不更新掌握度。' : '每人一份，答案解析附后；直接导出，不进入训练卷列表。多人下载按班级分文件夹。' }}</p>
        <WrongQuestionBookExport v-if="purpose === 'wrong_book'" :student-ids="studentIds" :volume-id="volumeId" :scope-keys="scopeKeys" :valid="valid" :blocked-reason="blockedReason" v-model:format="wrongBookFormat" v-model:job-id="wrongBookJobId" v-model:session-ids="wrongBookSessionIds" v-model:include-source-label="includeSourceLabel" v-model:include-answer-space="includeAnswerSpace" v-model:filter-current-needs="filterCurrentNeeds" />
        <template v-else>
          <span class="paper-caption">方式</span>
          <div class="app-segmented paper-mode" aria-label="出卷方式"><button type="button" :class="{ 'is-active': paperMode === 'individual' }" :aria-pressed="paperMode === 'individual'" @click="paperMode = 'individual'">一人一卷</button><button type="button" :class="{ 'is-active': paperMode === 'shared' }" :aria-pressed="paperMode === 'shared'" @click="paperMode = 'shared'">多人同卷</button></div>
          <p v-if="paperMode === 'shared'" class="paper-purpose-note">系统按成员的共同需要选题。想自己按失分点配题，<RouterLink to="/question-assembly">去班级组卷 →</RouterLink></p>
          <div class="paper-settings-grid">
            <label>{{ purpose === 'handout' && paperMode === 'individual' ? '每人题数上限' : '每卷题数' }}<input v-model.number="questionCount" class="app-input" aria-label="每卷题数" type="number" :min="purpose === 'training' ? 8 : 1" :max="purpose === 'training' ? 12 : undefined" step="1"><small>{{ purpose === 'training' ? '8–12 题' : '至少 1 题' }}</small></label>
            <label>难度上限<input v-model.number="difficultyMax" class="app-input" aria-label="难度上限" type="number" min="1" max="10" step="1"><small>1–10 级</small></label>
          </div>
          <section v-if="purpose === 'handout'" class="paper-composition">
            <h4>{{ paperMode === 'individual' ? '题量结构' : '选题上限' }}</h4>
            <label>同一{{ targetLabel }}最多<input v-model.number="maxQuestionsPerSkill" class="app-input" :aria-label="`同一${targetLabel}最多`" type="number" min="1" :max="questionCount" step="1">道</label>
            <template v-if="paperMode === 'individual'">
              <label>新练习最多<input :value="maxUnmeasuredQuestions ?? ''" @input="maxUnmeasuredQuestions = optionalQuestionLimit($event)" class="app-input" aria-label="新练习最多" type="number" min="0" :max="questionCount" step="1">道</label>
              <label>巩固题最多<input :value="maxConsolidationQuestions ?? ''" @input="maxConsolidationQuestions = optionalQuestionLimit($event)" class="app-input" aria-label="巩固题最多" type="number" min="0" :max="questionCount" step="1">道</label>
              <p>新练习和巩固留空时随总题量，填 0 跳过该类。同一{{ targetLabel }}上限对三类题合计生效。</p>
            </template>
          </section>
          <details class="paper-settings-more">
            <summary>选题细则<span v-if="sourceSummary"> · 已限定题目来源</span></summary>
            <div class="paper-rule-fields"><label v-if="purpose === 'training'">同一{{ targetLabel }}最多<input v-model.number="maxQuestionsPerSkill" class="app-input" :aria-label="`同一${targetLabel}最多`" type="number" min="1" :max="questionCount" step="1">道</label><label>解答题最多<input v-model.number="maxWrittenQuestions" class="app-input" aria-label="解答题最多" type="number" min="0" :max="questionCount" step="1">道</label><label>近期原题排除次数<input v-model.number="recentActivityCount" class="app-input" aria-label="近期原题排除次数" type="number" min="0" step="1">次</label></div>
            <p>{{ purpose === 'handout' ? '只排除考试原题，可复用历史训练题；0 = 不排除。' : '排除近期考试与训练原题；0 = 不排除。' }}</p>
            <details class="paper-source-filters" @toggle="onSourceToggle">
              <summary>题目来源 <span>{{ sourceSummary || '不限' }}</span></summary>
              <p>同一项可多选。不勾选表示不限，各项条件同时生效。</p>
              <AppButton v-if="sourceSummary" size="small" variant="ghost" @click="sourceFilters = { ...EMPTY_SOURCE_FILTERS }">清除来源筛选</AppButton>
              <p v-if="bank.papersState === 'loading'" role="status">正在读取题库试卷…</p>
              <p v-else-if="bank.papersState === 'error'" role="status">题库试卷暂时无法读取。<AppButton size="small" variant="ghost" @click="bank.loadPapers()">重试</AppButton></p>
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
                  <p v-else>没有符合条件的试卷。</p>
                </fieldset>
              </template>
            </details>
          </details>
        </template>
      </div>
    </div>
    <footer v-if="purpose !== 'wrong_book'" class="paper-sheet-foot">
      <p :class="valid ? 'paper-foot-summary' : 'paper-blocked'" role="status">{{ valid ? summary : blockedReason }}</p>
      <AppButton variant="primary" class="paper-main-action" data-testid="go-paper" :disabled="!valid || generating" @click="emit('goPaper')">{{ generating ? '正在生成…' : purpose === 'handout' ? '生成讲义草稿 →' : '生成训练卷草稿 →' }}</AppButton>
    </footer>
  </section>
</template>
<style scoped>
.paper-sheet{display:flex;flex-direction:column;min-height:0}
.paper-sheet-body{flex:1;min-height:0;overflow-y:auto;padding:var(--space-4) var(--space-4) var(--space-2)}
.paper-block{padding:var(--space-1) 0 var(--space-4)}
.paper-block+.paper-block{border-top:1px solid var(--color-border-subtle);padding-top:var(--space-4)}
.paper-name-chips{display:flex;flex-wrap:wrap;gap:var(--space-2)}
.paper-name-chip{display:inline-flex;align-items:center;gap:2px;height:26px;background:var(--color-bg-subtle);border-radius:var(--radius-tag);padding:0 2px 0 var(--space-2);font-size:var(--font-size-caption)}
.paper-chip-toggle{height:26px;min-height:0;border-radius:var(--radius-tag);background:var(--color-bg-subtle);border:0;padding:0 var(--space-3);font-size:var(--font-size-caption);color:var(--color-accent);cursor:pointer}
.paper-block-empty{margin:0;font-size:var(--font-size-caption);color:var(--color-text-muted)}
.paper-caption{display:block;font-size:var(--font-size-caption);color:var(--color-text-muted);margin:0 0 var(--space-2)}
.paper-purpose{display:flex;width:100%}.paper-purpose button{flex:1;padding-inline:var(--space-2)}
.paper-purpose-note a{color:var(--color-accent)}
.paper-purpose-note,.paper-composition p,.paper-settings-more p{font-size:var(--font-size-caption);color:var(--color-text-secondary);line-height:1.7;margin:var(--space-3) 0}
.paper-mode{display:flex;width:100%;margin-bottom:var(--space-4)}.paper-mode button{flex:1}
.paper-settings-grid{display:grid;grid-template-columns:1fr 1fr;gap:var(--space-3)}
.paper-settings-grid label{display:grid;gap:var(--space-2);font-size:var(--font-size-dense);color:var(--color-text-secondary)}
.paper-settings-grid input{width:100%;min-width:0}
.paper-settings-grid small{color:var(--color-text-muted);font-size:var(--font-size-caption)}
.paper-composition,.paper-settings-more{border-top:1px solid var(--color-border-subtle);padding-top:var(--space-3);margin-top:var(--space-4)}
h4{font-size:var(--font-size-dense);margin:0 0 var(--space-3)}
.paper-composition label,.paper-rule-fields label{display:flex;align-items:center;gap:var(--space-2);margin:var(--space-2) 0;font-size:var(--font-size-dense)}
.paper-composition input,.paper-rule-fields input{width:60px;margin-left:auto;text-align:center;min-height:var(--control-height-small)}
.paper-settings-more summary{font-size:var(--font-size-dense);cursor:pointer}
.paper-rule-fields{margin-top:var(--space-3)}
.paper-source-filters{border-top:1px solid var(--color-border-subtle);padding-top:var(--space-3)}
.paper-source-filters summary span{margin-left:var(--space-2);color:var(--color-text-secondary)}
.paper-source-filters fieldset{border:0;margin:var(--space-3) 0 0;padding:0;min-width:0;font-size:var(--font-size-dense)}
.paper-source-filters legend{padding:0;font-weight:600}
.paper-source-options{display:flex;flex-wrap:wrap;gap:0 var(--space-3)}
.paper-source-options label,.paper-source-list label{display:flex;align-items:baseline;gap:var(--space-2);padding-block:var(--space-2);cursor:pointer}
.paper-source-filters input[type="checkbox"]{flex:none;accent-color:var(--color-accent)}
.paper-source-search{display:grid;gap:var(--space-1);margin:var(--space-2) 0;color:var(--color-text-secondary)}
.paper-source-list{max-height:12rem;overflow-y:auto;overflow-wrap:anywhere;padding-inline:var(--space-1)}
.paper-sheet-foot{border-top:1px solid var(--color-border-default);padding:var(--space-3) var(--space-4);background:var(--color-bg-surface)}
.paper-foot-summary{margin:0 0 var(--space-2);font-size:var(--font-size-caption);color:var(--color-text-muted)}
.paper-blocked{margin:0 0 var(--space-2);font-size:var(--font-size-caption);color:var(--color-warning)}
.paper-sheet-foot :deep(.app-button){width:100%}
</style>
