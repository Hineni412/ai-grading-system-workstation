<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { Option as TOption, AutoComplete as TAutoComplete } from 'tdesign-vue-next'
import { controlPopupProps, vSelectInput } from '../../lib/utils'
import type { ScoreImportSheetInfo, ScoreSheetMapping } from '../../api/score-import'
import AppButton from '../design-system/AppButton.vue'
import TSelect from '../design-system/AppSelect.vue'
import StatePanel from '../design-system/StatePanel.vue'

const props = defineProps<{ sheet: ScoreImportSheetInfo; modelValue: ScoreSheetMapping }>()
const emit = defineEmits<{ 'update:modelValue': [value: ScoreSheetMapping]; cancel: [] }>()
const draft = ref<ScoreSheetMapping>({
  ...props.modelValue, columns: { ...props.modelValue.columns }, filters: { ...props.modelValue.filters },
})
const columnChoices = ['姓名', '学号', '班级', '总分', '题号', '得分', '科目', '卷别', '忽略']
const sample = computed(() => props.sheet.preview_rows ?? [])
// A sheet without a detected header reports row 0. The API accepts positive Excel row numbers.
const rowInput = ref<number | string>(props.modelValue.header_row || props.sheet.header_row || sample.value[0]?.row || 1)
const initialRow = rowInput.value
const initialMapping = JSON.stringify(draft.value)
const dirty = computed(() => rowInput.value !== initialRow || JSON.stringify(draft.value) !== initialMapping)
defineExpose({ dirty })
const headerRow = computed(() => Number(rowInput.value))
const rowValid = computed(() => Number.isSafeInteger(headerRow.value) && headerRow.value > 0)
const headerIndex = computed(() => sample.value.findIndex(row => row.row === headerRow.value))
const headerDepth = computed(() => draft.value.header_rows ?? (headerRow.value === props.sheet.header_row ? props.sheet.header_rows : null) ?? 1)
const sourceOpen = ref(!props.sheet.header_row)
const source = ref<HTMLElement>()
const sourceWidth = computed(() => Math.max(0, ...sample.value.map(row => row.cells.length)))
const headers = computed(() => {
  if (headerIndex.value < 0) return []
  const rows = sample.value.slice(headerIndex.value, headerIndex.value + headerDepth.value)
  return Array.from({ length: Math.max(...rows.map(row => row.cells.length)) }, (_, index) =>
    rows.map(row => row.cells[index]).filter(Boolean).join(' / '))
})
const examples = computed(() => {
  const start = headerIndex.value + headerDepth.value
  return sample.value.slice(start, start + 3)
})
const showFilters = ref(Object.values(draft.value.filters ?? {}).some(value => value.trim()))
function mappedHeader(index: number, original: string) {
  return draft.value.columns?.[index] ?? (headerRow.value === props.sheet.header_row
    ? props.sheet.columns?.find(c => c.index === index)?.header ?? original : original)
}
function column(index: number, value: string) { draft.value.columns = { ...draft.value.columns, [index]: value } }
function filter(index: number, value: string) { draft.value.filters = { ...draft.value.filters, [index]: value } }
function apply() {
  if (rowValid.value) emit('update:modelValue', { ...draft.value, header_row: headerRow.value })
}
function navigateRows(event: KeyboardEvent, index: number) {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const last = sample.value.length - 1
  const target = event.key === 'Home' ? 0 : event.key === 'End' ? last : index + (event.key === 'ArrowDown' ? 1 : -1)
  source.value?.querySelectorAll<HTMLButtonElement>('tbody button')[target]?.focus()
}
async function toggleSource() {
  sourceOpen.value = !sourceOpen.value
  if (!sourceOpen.value) return
  await nextTick()
  const row = source.value?.querySelector<HTMLElement>('[aria-pressed=true]')
  if (source.value && row) source.value.scrollTop = row.offsetTop - source.value.clientHeight / 2
}
</script>

<template>
  <section id="import-sheet-editor" class="sheet-mapping" aria-label="校正工作表">
    <header class="mapping-heading">
      <h3>校正「{{ sheet.name }}」</h3>
    </header>
    <div class="mapping-options">
      <label>表头起始行
        <input v-model.number="rowInput" class="app-input" type="number" min="1" step="1"
          :aria-invalid="!rowValid" :aria-describedby="!rowValid ? 'mapping-row-error' : undefined">
      </label>
      <label>表头占几行
        <TSelect v-select-input :value="draft.header_rows ?? ''" @change="draft.header_rows = typeof $event === 'number' ? $event : undefined">
          <TOption value="" label="自动识别" />
          <TOption v-for="n in 4" :key="n" :value="n" :label="n + ' 行'" />
        </TSelect>
      </label>
      <label>表格内容
        <TSelect v-select-input :value="draft.kind ?? ''" @change="draft.kind = $event === 'scores' || $event === 'options' ? $event : undefined">
          <TOption value="" label="自动识别" /><TOption value="scores" label="题目得分" /><TOption value="options" label="学生选项" />
        </TSelect>
      </label>
      <AppButton v-if="sample.length" variant="disclosure" size="small" :aria-expanded="sourceOpen"
        aria-controls="mapping-source" @click="toggleSource">{{ sourceOpen ? '收起原表' : '从原表选表头' }}</AppButton>
    </div>
    <p v-if="!rowValid" id="mapping-row-error" role="alert">表头起始行应为大于 0 的整数。</p>
    <div v-if="sourceOpen && sample.length" id="mapping-source" ref="source" class="mapping-scroll">
      <table class="app-table app-table--preview" aria-label="原表预览">
        <thead><tr><th scope="col">选择起始行</th><th v-for="i in sourceWidth" :key="i" scope="col">第 {{ i }} 列</th></tr></thead>
        <tbody>
          <tr v-for="(row, i) in sample" :key="row.row" :class="{ 'is-header': headerIndex >= 0 && i >= headerIndex && i < headerIndex + headerDepth }">
            <th scope="row"><AppButton variant="ghost" size="small" :aria-pressed="row.row === headerRow"
              :tabindex="i === Math.max(0, headerIndex) ? 0 : -1" @keydown="navigateRows($event, i)"
              :aria-label="`将第 ${row.row} 行设为表头起始行`" @click="rowInput = row.row">第 {{ row.row }} 行</AppButton></th>
            <td v-for="n in sourceWidth" :key="n">{{ row.cells[n - 1] || '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <template v-if="headers.length">
      <div class="mapping-guide">
        <p>只改识别有误的列。可输入题号，如 14(1)、9-13，或选「忽略」。</p>
        <AppButton variant="disclosure" size="small" :aria-expanded="showFilters" @click="showFilters = !showFilters">
          按列筛选行<template v-if="Object.values(draft.filters ?? {}).some(v => v.trim())">（已设置）</template>
        </AppButton>
      </div>
      <p v-if="showFilters">混合科目或卷别时，在相应列填入「数学」「A卷」等原表值。收起后筛选仍生效，清空可取消。</p>
      <div class="mapping-columns">
        <table class="app-table" aria-label="成绩表列对应">
          <thead><tr><th scope="col">原表列</th><th scope="col">数据示例</th><th scope="col">导入为</th><th v-if="showFilters" scope="col">只保留此值</th></tr></thead>
          <tbody>
            <tr v-for="(header, i) in headers" :key="i">
              <th scope="row"><span>第 {{ i + 1 }} 列</span>{{ header || '空表头' }}</th>
              <td class="mapping-example">{{ examples.map(r => r.cells[i] || '—').join('、') || '—' }}</td>
              <td><TAutoComplete v-select-input :popup-props="controlPopupProps" class="app-autocomplete" :options="columnChoices"
                filterable :aria-label="`${sheet.name} 第 ${i + 1} 列对应`" :value="mappedHeader(i, header)" @change="column(i, $event)" /></td>
              <td v-if="showFilters"><input class="app-input" :aria-label="`${sheet.name} 第 ${i + 1} 列筛选`"
                placeholder="不筛选" :value="draft.filters?.[i] ?? ''" @input="filter(i, ($event.target as HTMLInputElement).value)"></td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
    <StatePanel v-else-if="rowValid" compact kind="empty" title="原表预览里没有这一行的列名"
      description="请核对行号。表头在预览范围外时，仍可应用校正并查看识别结果。" />
    <footer class="mapping-footer">
      <p>{{ modelValue.ignore ? '应用后会勾选这张工作表。' : '' }}校正随确认导入一起保存。</p>
      <div>
        <AppButton variant="ghost" size="small" @click="emit('cancel')">取消</AppButton>
        <AppButton variant="primary" size="small" :disabled="!rowValid" @click="apply">应用校正并预览</AppButton>
      </div>
    </footer>
  </section>
</template>

<style scoped>
.sheet-mapping { padding: var(--space-4); background: var(--color-bg-subtle); border-block: var(--border-width) solid var(--color-border-default); overflow-wrap: anywhere; }
.mapping-heading, .mapping-guide, .mapping-footer, .mapping-options { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-2) var(--space-4); }
.mapping-heading h3 { margin: 0; font-size: var(--font-size-dense); }
.sheet-mapping p, .mapping-example, .mapping-columns th span, .mapping-options label { font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.sheet-mapping p { margin: var(--space-1) 0; }
.sheet-mapping [role=alert] { color: var(--color-danger); }
.mapping-options { align-items: end; justify-content: flex-start; margin-block: var(--space-2); }
.mapping-options label { display: grid; gap: var(--space-1); }
.mapping-options :is(.app-input, .app-select) { width: 10rem; }
.mapping-scroll, .mapping-columns {
  position: relative; overflow: auto; max-height: 40vh; background: var(--color-bg-surface);
  margin-block: var(--space-2); scroll-padding-block-start: var(--space-9);
}
.mapping-scroll { max-height: 26vh; }
.sheet-mapping .app-table { border-collapse: separate; border-spacing: 0; }
.sheet-mapping .app-table :is(th, td) { padding: var(--space-1) var(--space-3); }
.sheet-mapping .app-table thead th { position: sticky; top: 0; z-index: 2; padding-block: var(--space-2); background: var(--color-bg-subtle); }
.mapping-scroll td { min-width: 6rem; max-width: 24rem; }
.mapping-scroll .app-table th:first-child { position: sticky; left: 0; min-width: 8rem; }
.mapping-scroll tbody th { background: var(--color-bg-surface); }
.mapping-scroll .is-header > * { background: var(--color-accent-subtle); color: var(--color-accent-active); }
.mapping-columns .app-table { min-width: 560px; table-layout: fixed; }
.mapping-columns th span { margin-inline-end: var(--space-3); font-weight: var(--font-weight-regular); }
.mapping-columns :is(.app-input, .app-autocomplete) { width: 100%; min-width: 0; }
.mapping-columns tbody tr:focus-within { background: var(--color-accent-subtle); }
.mapping-footer { margin-block-start: var(--space-3); }
</style>
