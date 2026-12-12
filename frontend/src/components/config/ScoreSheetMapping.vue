<script setup lang="ts">
import { controlPopupProps, vSelectInput } from '../../lib/utils'
import { Option as TOption, AutoComplete as TAutoComplete } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, ref } from 'vue'
import type { ScoreImportSheetInfo, ScoreSheetMapping } from '../../api/score-import'
import AppButton from '../design-system/AppButton.vue'
const props = defineProps<{ sheet: ScoreImportSheetInfo; modelValue: ScoreSheetMapping }>()
const emit = defineEmits<{ 'update:modelValue': [value: ScoreSheetMapping]; cancel: [] }>()
const draft = ref<ScoreSheetMapping>({ ...props.modelValue, header_row: props.modelValue.header_row ?? props.sheet.header_row ?? 1, columns: { ...props.modelValue.columns }, filters: { ...props.modelValue.filters } })
const columnChoices = ['姓名', '学号', '班级', '总分', '题号', '得分', '科目', '卷别', '忽略']
const headerRow = computed(() => draft.value.header_row ?? props.sheet.header_row ?? 1)
const headers = computed(() => props.sheet.preview_rows?.find(r => r.row === headerRow.value)?.cells ?? [])
function mappedHeader(index: number, original: string) {
  return draft.value.columns?.[index] ?? (headerRow.value === props.sheet.header_row
    ? props.sheet.columns?.find(c => c.index === index)?.header ?? original : original)
}
const examples = computed(() => (props.sheet.preview_rows ?? []).filter(r => r.row >= headerRow.value + (draft.value.header_rows ?? props.sheet.header_rows ?? 1)).slice(0, 3))
function column(index: number, value: string) { draft.value.columns = { ...draft.value.columns, [index]: value } }
function filter(index: number, value: string) { draft.value.filters = { ...draft.value.filters, [index]: value } }
function apply() { emit('update:modelValue', { ...draft.value }) }
</script>

<template>
  <section class="sheet-mapping" aria-label="校正工作表">
    <header class="mapping-heading"><div><h3>校正「{{ sheet.name }}」</h3><p>先确认表头位置，再修改识别有误的列。正确的列保持原样。</p></div><AppButton variant="ghost" size="small" @click="emit('cancel')">取消</AppButton></header>
    <div class="mapping-options">
      <label>表头从第几行开始<input v-model.number="draft.header_row" class="app-input" type="number" min="1" :placeholder="String(headerRow)"></label>
      <label>表头占几行<TSelect v-select-input :value="draft.header_rows ?? ''" @change="draft.header_rows = typeof $event === 'number' ? $event : undefined" class="app-select"><TOption value="" label="自动识别" /><TOption v-for="n in 4" :key="n" :value="n" :label="(n) + ' 行'" /></TSelect></label>
      <label>表格内容<TSelect v-select-input :value="draft.kind ?? ''" @change="draft.kind = $event === 'scores' || $event === 'options' ? $event : undefined" class="app-select"><TOption value="" label="自动识别" /><TOption value="scores" label="题目得分" /><TOption value="options" label="学生选项" /></TSelect></label>
    </div>
    <details class="mapping-source"><summary>查看原表前几行，确认表头位置</summary><div class="mapping-scroll"><table class="app-table app-table--preview"><thead><tr><th>原表行号</th><th v-for="(_, i) in headers" :key="i">{{ i + 1 }}</th></tr></thead><tbody><tr v-for="row in (sheet.preview_rows ?? []).slice(0, 6)" :key="row.row"><th>{{ row.row }}</th><td v-for="(_, i) in headers" :key="i">{{ row.cells[i] || '—' }}</td></tr></tbody></table></div></details>
    <p class="mapping-guide">“导入为”可选姓名、学号、班级，或输入题号，如 14(1)、9-13。不需要的列选“忽略”。</p>
    <div class="mapping-columns"><table class="app-table"><thead><tr><th>原表列</th><th>数据示例</th><th>导入为</th><th>只保留此值 <small>可选</small></th></tr></thead><tbody>
      <tr v-for="(header, i) in headers" :key="i"><th scope="row"><small>第 {{ i + 1 }} 列</small>{{ header || '空表头' }}</th><td class="mapping-example">{{ examples.map(r => r.cells[i] || '—').join('、') }}</td>
        <td><TAutoComplete v-select-input :popup-props="controlPopupProps" class="app-autocomplete" :options="columnChoices" filterable :aria-label="`${sheet.name} 第 ${i + 1} 列对应`" :value="mappedHeader(i, header)" @change="column(i, $event)" /></td>
        <td><input class="app-input" :aria-label="`${sheet.name} 第 ${i + 1} 列筛选`" placeholder="不筛选" :value="draft.filters?.[i] ?? ''" @change="filter(i, ($event.target as HTMLInputElement).value)"></td>
      </tr>
    </tbody></table></div>
    <footer class="mapping-footer"><p>只有混合科目或卷别时，才需填写筛选值，如“数学”“A卷”。</p><AppButton variant="primary" size="small" @click="apply">应用校正并预览</AppButton></footer>
  </section>
</template>

<style scoped>
.sheet-mapping { padding: var(--space-4); background: var(--color-bg-subtle); border-block: 1px solid var(--color-border-default); }
.mapping-heading, .mapping-footer { display: flex; justify-content: space-between; align-items: center; gap: var(--space-4); }
.mapping-heading h3 { margin: 0; font-size: var(--font-size-dense); }
.mapping-heading p, .mapping-guide, .mapping-footer p { margin: var(--space-2) 0; font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.mapping-options { display: flex; flex-wrap: wrap; gap: var(--space-4); margin-block: var(--space-4); }
.mapping-options label { display: grid; gap: var(--space-2); font-size: var(--font-size-caption); }
.mapping-options .app-input { width: 10rem; }
.mapping-source { margin-block: var(--space-3); font-size: var(--font-size-caption); }
.mapping-source summary { cursor: pointer; color: var(--color-accent); }
.mapping-scroll, .mapping-columns { overflow: auto; max-height: 24rem; }
.mapping-scroll td { min-width: 5rem; white-space: nowrap; }
.mapping-columns { background: var(--color-bg-surface); }
.mapping-columns .app-table { min-width: 560px; table-layout: fixed; }
.mapping-columns thead th { position: sticky; top: 0; background: var(--color-bg-subtle); }
.mapping-columns th small { display: block; font-weight: normal; color: var(--color-text-secondary); }
.mapping-columns .app-input, .mapping-columns .app-autocomplete { width: 100%; min-width: 0; }
.mapping-example { font-size: var(--font-size-caption); color: var(--color-text-secondary); overflow-wrap: anywhere; }
.mapping-footer { margin-block-start: var(--space-3); }
@media (max-width: 720px) { .mapping-heading, .mapping-footer { flex-wrap: wrap; } }
</style>
