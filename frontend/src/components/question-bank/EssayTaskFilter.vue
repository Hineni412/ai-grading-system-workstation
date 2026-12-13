<script setup lang="ts">
import { ChevronDown, X } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import { moveChoice } from './question-navigation'
import StatePanel from '../design-system/StatePanel.vue'
import { questionBankApi, type EssayCatalog, type QuestionBankFacet } from '../../api/question-bank'

const props = defineProps<{ enabled: boolean; facets?: QuestionBankFacet[]; facetsPending: boolean; facetsError: boolean }>()
const mode = defineModel<'any' | 'all'>('mode', { required: true })
const emit = defineEmits<{ retry: [] }>()
const terms = defineModel<string[]>('terms', { required: true })
const modes = [{ value: 'any', label: '其中含有' }, { value: 'all', label: '整题都是' }] as const
const popover = ref<HTMLDetailsElement | null>(null)
const catalog = ref<EssayCatalog>()
const loadingCatalog = ref(false)
const catalogError = ref(false)
const selectedGroup = ref('')
const conditionBase = ref('')
const drawingTool = ref('')
const drawingGrid = ref(false)

const counts = computed(() => new Map(props.facets?.map(item => [item.value, item.count])))
const groups = computed(() => {
  if (!catalog.value) return []
  return [
    ...Object.entries(catalog.value.groups).map(([name, tasks]) => ({
      name,
      terms: name === '直接运算' ? [name, '运算与求解', ...tasks] : [name, ...tasks],
    })),
    { name: '实际应用', terms: ['实际应用'] },
  ]
})
const group = computed(() => groups.value.find(item => item.name === selectedGroup.value)
  ?? groups.value.find(item => item.terms.some(term => counts.value.has(term)))
  ?? groups.value[0])
const availableTerms = computed(() => group.value?.terms.filter(term => counts.value.has(term)) ?? [])
const withConditions = computed(() => new Set(props.facets?.filter(item => item.value.includes('|')).map(item => baseTerm(item.value))))
const conditions = computed(() => props.facets?.filter(item => item.value.startsWith(conditionBase.value + '|')) ?? [])
const drawingTools = computed(() => (catalog.value?.tools ?? []).filter(tool => counts.value.has('几何作图|' + tool)))
const otherDrawingConditions = computed(() => conditions.value.filter(item => item.value.split('|').slice(1)
  .some(value => value !== '格点' && !catalog.value?.tools.includes(value))))
const drawingTerm = computed(() => ['几何作图', drawingTool.value, drawingGrid.value ? '格点' : ''].filter(Boolean).join('|'))

function baseTerm(term: string) { return term.split('|', 1)[0] }
function termLabel(term: string) { return term.split('|').join(' · ') }
function conditionLabel(term: string) { return termLabel(term.slice(conditionBase.value.length + 1)) }
function countLabel(term: string) {
  if (props.facetsPending) return '计算中…'
  const action = terms.value.includes(term) ? '当前' : mode.value === 'all' ? '选中后' : '加上后'
  return `${action} ${counts.value.get(term) ?? 0} 题`
}
function canToggleTerm(term: string) {
  return terms.value.includes(term) || (!props.facetsPending && Boolean(counts.value.get(term)))
}

async function loadCatalog() {
  if (catalog.value || loadingCatalog.value) return
  loadingCatalog.value = true
  catalogError.value = false
  try { catalog.value = await questionBankApi.essayCatalog() }
  catch { catalogError.value = true }
  finally { loadingCatalog.value = false }
}

function togglePopover() {
  if (popover.value?.open && props.enabled) void loadCatalog()
}
function checkEnabled(event: MouseEvent) {
  if (!props.enabled) event.preventDefault()
}
watch(() => props.enabled, enabled => {
  if (!enabled && popover.value) {
    popover.value.open = false
    conditionBase.value = ''
  }
})

function chooseMode(value: 'any' | 'all') {
  if (mode.value === value) return
  mode.value = value
  terms.value = []
  conditionBase.value = ''
}
function chooseGroup(name: string) {
  selectedGroup.value = name
  conditionBase.value = ''
}
function removeTerm(term: string) {
  terms.value = terms.value.filter(value => value !== term)
}
function toggleTerm(term: string) {
  if (!canToggleTerm(term)) return
  if (group.value) selectedGroup.value = group.value.name
  if (terms.value.includes(term)) removeTerm(term)
  else terms.value = mode.value === 'all' ? [term] : [...terms.value, term]
}
function toggleConditions(term: string) {
  conditionBase.value = conditionBase.value === term ? '' : term
  if (conditionBase.value === '几何作图') {
    const qualifiers = terms.value.find(value => value.startsWith('几何作图|'))?.split('|').slice(1) ?? []
    drawingTool.value = drawingTools.value.find(tool => qualifiers.includes(tool)) ?? ''
    drawingGrid.value = qualifiers.includes('格点')
  }
}
</script>

<template>
  <details ref="popover" class="qb-label-popover qb-essay-task-filter fx-disclosure-popover" @toggle="togglePopover">
    <summary :class="{ 'is-active': terms.length > 0 }" :aria-disabled="!enabled || undefined"
      :aria-label="terms.length ? `解答任务，已选 ${terms.length} 项` : '解答任务'"
      :tabindex="enabled ? undefined : -1" :title="enabled ? undefined : '选中「解答」后可用'" @click="checkEnabled">
      解答任务
      <span class="qb-essay-task-indicator" aria-hidden="true">
        <span v-if="terms.length">{{ terms.length }}</span>
        <ChevronDown v-else class="qb-caret" />
      </span>
    </summary>
    <div v-if="enabled" class="qb-essay-task-menu">
      <div class="app-segmented qb-essay-task-modes" role="group" aria-label="解答任务匹配范围" @keydown="moveChoice($event, 'horizontal', false)">
        <button v-for="item in modes" :key="item.value" type="button" :aria-pressed="mode === item.value" @click="chooseMode(item.value)">{{ item.label }}</button>
      </div>
      <div class="qb-essay-task-selections" role="group" aria-label="已选解答任务">
        <button v-for="term in terms" :key="term" type="button" class="qb-filter-chip is-active"
          :aria-label="`移除 ${termLabel(term)}`" @click="removeTerm(term)">{{ termLabel(term) }}<X :size="14" aria-hidden="true" /></button>
      </div>
      <StatePanel v-if="catalogError" compact kind="error" title="解答任务词表暂时无法读取" retry-label="重试" @retry="loadCatalog" />
      <StatePanel v-else-if="!catalog || (!facets && !facetsError)" compact kind="loading" title="正在读取解答任务…" />
      <StatePanel v-else-if="facetsError" compact kind="error" title="解答任务题数暂时无法读取" retry-label="重试" @retry="emit('retry')" />
      <div v-else class="qb-essay-task-groups">
        <div class="qb-essay-task-categories" role="group" aria-label="任务分类" @keydown="moveChoice">
          <button v-for="item in groups" :key="item.name" type="button" class="qb-essay-task-choice"
            :aria-pressed="group?.name === item.name" @click="chooseGroup(item.name)">{{ item.name }}</button>
        </div>
        <div class="qb-essay-task-options" role="group" :aria-label="group?.name" :aria-busy="facetsPending || undefined">
          <p v-if="!availableTerms.length" class="qb-essay-task-status" role="status">当前范围没有这类题。</p>
          <template v-for="term in availableTerms" :key="term">
            <div class="qb-essay-task-option-row">
              <button type="button" class="qb-essay-task-choice" :aria-pressed="terms.includes(term)"
                :aria-disabled="!canToggleTerm(term) || undefined" @click="toggleTerm(term)">
                {{ term === group?.name && term !== '实际应用' ? '不限细类' : term }}<small>{{ countLabel(term) }}</small>
              </button>
              <button v-if="withConditions.has(term)" type="button" class="qb-essay-task-link"
                :aria-expanded="conditionBase === term" @click="toggleConditions(term)">{{ term === '几何作图' ? '工具与条件' : '限定条件' }}</button>
            </div>
            <Transition name="fx-disclosure">
              <div v-if="conditionBase === term && withConditions.has(term)" class="qb-essay-task-conditions">
                <template v-if="term === '几何作图'">
                  <div v-if="drawingTools.length" class="qb-essay-task-tools" role="group" aria-label="作图工具">
                    <button v-for="tool in ['', ...drawingTools]" :key="tool" type="button" class="qb-filter-chip"
                      :class="{ 'is-active': drawingTool === tool }" :aria-pressed="drawingTool === tool" @click="drawingTool = tool">{{ tool || '不限工具' }}</button>
                  </div>
                  <label v-if="counts.has('几何作图|格点')" class="qb-essay-task-grid">
                    <input type="checkbox" v-model="drawingGrid">格点
                  </label>
                  <button v-if="drawingTools.length || counts.has('几何作图|格点')" type="button" class="qb-essay-task-choice"
                    :disabled="drawingTerm === term" :aria-disabled="!canToggleTerm(drawingTerm) || undefined" @click="toggleTerm(drawingTerm)">
                    {{ terms.includes(drawingTerm) ? '取消条件' : '应用条件' }}<small v-if="drawingTerm !== term">{{ countLabel(drawingTerm) }}</small>
                  </button>
                </template>
                <button v-for="item in term === '几何作图' ? otherDrawingConditions : conditions" :key="item.value" type="button"
                  class="qb-essay-task-choice" :aria-pressed="terms.includes(item.value)"
                  :aria-disabled="!canToggleTerm(item.value) || undefined" @click="toggleTerm(item.value)">
                  {{ conditionLabel(item.value) }}<small>{{ countLabel(item.value) }}</small>
                </button>
              </div>
            </Transition>
          </template>
        </div>
      </div>
    </div>
  </details>
</template>

<style scoped>
.qb-essay-task-filter > summary {
  gap: 6px;
  height: 24px;
  border-radius: 999px;
  white-space: nowrap;
}
.qb-essay-task-filter > summary[aria-disabled="true"] {
  color: var(--color-text-muted);
  border-color: var(--color-border-subtle);
  background: var(--color-bg-subtle);
  cursor: default;
}
.qb-essay-task-filter > summary.is-active,
.qb-essay-task-filter[open] > summary {
  color: var(--color-accent);
  background: var(--color-accent-subtle);
  border-color: var(--color-accent);
}
.qb-essay-task-indicator {
  display: grid;
  place-items: center;
  inline-size: 18px;
  font-variant-numeric: tabular-nums;
  font-weight: var(--font-weight-semibold);
}
.qb-essay-task-filter[open] .qb-caret { transform: rotate(180deg); }
.qb-essay-task-filter > .qb-essay-task-menu {
  inset-inline: 0 auto;
  width: 414px;
  font-size: var(--font-size-caption);
}
.qb-essay-task-menu .qb-essay-task-modes { width: max-content; }
.qb-essay-task-tools {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.qb-essay-task-selections {
  box-sizing: border-box;
  block-size: calc(var(--control-height-small) + var(--space-1));
  display: flex;
  align-items: flex-start;
  gap: 5px;
  padding: 2px;
  margin-bottom: var(--space-2);
  overflow-x: auto;
  overflow-y: hidden;
  scrollbar-width: thin;
}
.qb-essay-task-selections > button { flex: none; gap: 4px; }
.qb-essay-task-groups {
  display: grid;
  grid-template-columns: 112px minmax(0, 1fr);
  border-top: 1px solid var(--color-border-subtle);
  padding-top: var(--space-2);
}
.qb-essay-task-categories {
  padding-inline-end: var(--space-2);
  border-inline-end: 1px solid var(--color-border-subtle);
}
.qb-essay-task-options { padding-inline-start: var(--space-2); }
.qb-essay-task-option-row {
  display: flex;
  align-items: center;
  gap: 3px;
}
.qb-essay-task-choice {
  width: 100%;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--space-1);
  min-height: var(--control-height-small);
  padding: 0 var(--space-2);
  border: 0;
  border-radius: var(--radius-control);
  text-align: start;
  background: transparent;
  color: var(--color-text-primary);
  cursor: pointer;
}
.qb-essay-task-choice:hover:not(:disabled, [aria-disabled="true"]), .qb-essay-task-link:hover { background: var(--color-bg-subtle); }
.qb-essay-task-choice[aria-disabled="true"] { color: var(--color-text-muted); cursor: default; }
.qb-essay-task-choice[aria-pressed="true"] {
  background: var(--color-accent-subtle);
  color: var(--color-accent);
  font-weight: var(--font-weight-semibold);
}
.qb-essay-task-choice > small, .qb-essay-task-status { color: var(--color-text-muted); }
.qb-essay-task-choice > small { flex: none; min-inline-size: 7em; text-align: end; white-space: nowrap; font-variant-numeric: tabular-nums; }
.qb-essay-task-choice:disabled { opacity: .55; cursor: default; }
.qb-essay-task-link {
  flex: none;
  padding: var(--space-1);
  border: 0;
  border-radius: var(--radius-control);
  color: var(--color-accent);
  background: transparent;
  white-space: nowrap;
  cursor: pointer;
}
.qb-essay-task-conditions {
  margin: var(--space-1) 0;
  padding: var(--space-1);
  background: var(--color-bg-subtle);
  border-radius: var(--radius-control);
}
.qb-essay-task-conditions .qb-essay-task-grid {
  display: flex;
  align-items: center;
  gap: var(--space-1);
}
.qb-essay-task-grid input { accent-color: var(--color-accent); }
.qb-essay-task-status { margin: var(--space-2); }
</style>
