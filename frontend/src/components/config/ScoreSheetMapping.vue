<script setup lang="ts">
import { computed } from 'vue'
import type { ScoreImportSheetInfo, ScoreSheetMapping } from '../../api/score-import'
const props = defineProps<{ sheet: ScoreImportSheetInfo; modelValue: ScoreSheetMapping }>()
const emit = defineEmits<{ 'update:modelValue': [value: ScoreSheetMapping] }>()
const headerRow = computed(() => props.modelValue.header_row ?? props.sheet.header_row ?? 1)
const headers = computed(() => props.sheet.preview_rows?.find(r => r.row === headerRow.value)?.cells ?? [])
function change(value: Partial<ScoreSheetMapping>) { emit('update:modelValue', { ...props.modelValue, ...value }) }
function column(index: number, value: string) { change({ columns: { ...props.modelValue.columns, [index]: value } }) }
</script>
<template>
  <details class="sheet-mapping">
    <summary>校正表头和列对应</summary>
    <div class="mapping-options">
      <label><input type="checkbox" :checked="modelValue.ignore" @change="change({ ignore: ($event.target as HTMLInputElement).checked })"> 本次忽略此表</label>
      <label>表头首行 <input class="app-input" type="number" min="1" :value="headerRow" @change="change({ header_row: Number(($event.target as HTMLInputElement).value) })"></label>
      <label>表头行数 <select class="app-input" :value="modelValue.header_rows ?? 1" @change="change({ header_rows: Number(($event.target as HTMLSelectElement).value) })"><option v-for="n in 4" :key="n" :value="n">{{ n }}</option></select></label>
      <label>内容 <select class="app-input" :value="modelValue.kind ?? sheet.kind" @change="change({ kind: ($event.target as HTMLSelectElement).value as 'scores' | 'options' })"><option value="unrecognized" disabled>待对应</option><option value="scores">题目得分</option><option value="options">学生选项</option></select></label>
    </div>
    <p>列对应填写“姓名”“学号”“班级”“总分”或题号，如“9”“14(1)”“9-13”。填“忽略”可跳过某列。长表使用“题号”和“得分”两列。</p>
    <p>科目或卷别混在同一表时，在该列筛选中填写本次要保留的原文值，例如“数学”或“A卷”。留空表示不筛选。</p>
    <div class="mapping-scroll"><table class="app-table"><thead><tr><th>行号</th><th v-for="(_, i) in headers" :key="i">第 {{ i + 1 }} 列</th></tr></thead>
      <tbody><tr><th>列对应</th><td v-for="(header, i) in headers" :key="i"><input class="app-input" :aria-label="`${sheet.name} 第 ${i + 1} 列对应`" :value="modelValue.columns?.[i] ?? header" @change="column(i, ($event.target as HTMLInputElement).value)"></td></tr>
        <tr><th>列筛选</th><td v-for="(_, i) in headers" :key="i"><input class="app-input" :aria-label="`${sheet.name} 第 ${i + 1} 列筛选`" :value="modelValue.filters?.[i] ?? ''" @change="change({ filters: { ...modelValue.filters, [i]: ($event.target as HTMLInputElement).value } })"></td></tr>
        <tr v-for="row in (sheet.preview_rows ?? []).filter(r => r.row >= headerRow).slice(0, 5)" :key="row.row"><th>{{ row.row }}</th><td v-for="(_, i) in headers" :key="i">{{ row.cells[i] }}</td></tr>
      </tbody></table></div>
  </details>
</template>
<style scoped>
.sheet-mapping { margin-block: var(--space-2); font-weight: normal; }
.mapping-options { display: flex; flex-wrap: wrap; gap: var(--space-3); margin-block: var(--space-3); }
.mapping-options input[type=number] { width: 5rem; }
.mapping-scroll { overflow-x: auto; max-width: 65vw; }
.mapping-scroll .app-input { min-width: 7rem; }
</style>
