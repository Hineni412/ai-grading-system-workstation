<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Option as TOption, Checkbox as TCheckbox } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import FeedbackBanner from '@/components/design-system/FeedbackBanner.vue'
import AppButton from '@/components/design-system/AppButton.vue'

import { computed, ref } from 'vue'
import { formatClassName } from '../../utils/class-label'
import AppDialog from '../design-system/AppDialog.vue'

import type { StudentImportOperation } from '../../api/students'
import { useStudentRosterStore } from '../../stores/students'
import StatePanel from '../design-system/StatePanel.vue'
import StatusBadge from '../design-system/StatusBadge.vue'

const roster = useStudentRosterStore()
const selectedFile = ref<File | null>(null)
const mappingFields = ['student_code', 'name', 'class_name'] as const

const open = computed({
  get: () => selectedFile.value !== null,
  set: value => {
    if (value || roster.importState === 'committing') return
    selectedFile.value = null
    previousSelection.value = null
    if (roster.loadState !== 'error') roster.errorMessage = ''
    roster.resetImport()
  },
})
const onlyChanges = ref(true)
const visibleRows = computed(() => roster.preview?.rows.filter(row => !onlyChanges.value || row.operation !== 'unchanged') ?? [])
const mappingChanged = computed(() => {
  const preview = roster.preview
  return preview !== null && mappingFields.some(field => roster.importMapping[field] !== preview.mapping[field])
})
const canWrite = computed(() => roster.selectedImportRows.length > 0 && !mappingChanged.value
  && roster.importState === 'previewed')
const busy = computed(() => roster.importState === 'committing' || roster.importState === 'previewing')
const selectable = computed(() => roster.preview?.rows.filter(row => row.selectable).map(row => row.source_row) ?? [])
const selected = computed(() => new Set(roster.selectedSourceRows))
const previousSelection = ref<number[] | null>(null)
const commitFailed = ref(false)
const mappingLabels = { student_code: '学号', name: '姓名', class_name: '班级' }
function toggleAll(checked: boolean) {
  previousSelection.value = roster.selectedSourceRows
  roster.selectedSourceRows = checked ? [...selectable.value] : []
}
function restoreSelection() {
  if (previousSelection.value) roster.selectedSourceRows = previousSelection.value
  previousSelection.value = null
}
function restoreMapping() {
  if (roster.preview) roster.importMapping = { ...roster.preview.mapping }
}
const picker = ref<HTMLInputElement | null>(null)
const operationLabels: Record<StudentImportOperation, string> = {
  insert: '新增',
  update: '更新',
  unchanged: '无变化',
  invalid: '有问题',
  duplicate: '重复行',
}

const operationTones: Record<StudentImportOperation, 'success' | 'info' | 'neutral' | 'danger' | 'warning'> = {
  insert: 'success',
  update: 'info',
  unchanged: 'neutral',
  invalid: 'danger',
  duplicate: 'warning',
}

const countedOperations = computed(() => (Object.keys(operationLabels) as StudentImportOperation[])
  .filter(operation => roster.preview?.counts[operation]))

function chooseFile(event: Event): void {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0] ?? null
  input.value = ''
  if (!file) return
  roster.resetImport()
  commitFailed.value = false
  previousSelection.value = null
  selectedFile.value = file
  onlyChanges.value = true
  void roster.previewFile(file)
}

async function applyMapping() {
  const file = selectedFile.value
  if (!file || busy.value) return
  commitFailed.value = false
  previousSelection.value = null
  const excluded = new Set(roster.preview?.rows.filter(row => row.selectable && !selected.value.has(row.source_row)).map(row => row.source_row))
  await roster.previewFile(file, { ...roster.importMapping })
  if (selectedFile.value === file && roster.importState === 'previewed' && excluded.size) {
    roster.selectedSourceRows = roster.selectedSourceRows.filter(row => !excluded.has(row))
  }
}

async function commit(): Promise<void> {
  if (!canWrite.value) return
  await roster.commitPreview()
  if (roster.importState === 'committed') {
    open.value = false
    await roster.load({ page: 1 })
  } else {
    commitFailed.value = roster.importState === 'error'
  }
}
</script>
<template>
  <div class="student-import-trigger">
    <span class="settings-note">CSV / Excel</span>
    <AppButton variant="secondary" :loading="roster.importState === 'previewing'" loading-label="正在比对学生名单" @click="picker?.click()">导入名单</AppButton>
    <input ref="picker" tabindex="-1" class="sr-only" type="file" aria-label="选择学生名单" accept=".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" @change="chooseFile">
  </div>
  <AppDialog
    :open="open"
    title="导入名单"
    class="student-import-dialog"
    :dismissible="roster.importState !== 'committing'"
    @update:open="(value: boolean) => { open = value }"
  >
    <template #header-extra>
      <span class="settings-note student-import__filename">{{ selectedFile?.name }}</span>
      <AppButton variant="ghost" :disabled="roster.importState === 'committing' || roster.importState === 'previewing'" @click="picker?.click()">换一个文件</AppButton>
    </template>
        <template v-if="roster.preview">
          <div class="student-import__mapping" role="group" aria-label="表格列对应">
            <label v-for="field in mappingFields" :key="field">
              <span>{{ mappingLabels[field] }}</span>
              <TSelect v-select-input :value="roster.importMapping[field] ?? 0" @change="roster.importMapping[field] = typeof $event === 'string' ? $event : null" class="app-select" :aria-label="`${mappingLabels[field]}列`" :disabled="busy">
                <TOption :value="0" :label="(field === 'class_name' ? '不导入班级' : '请选择')" />
                <TOption v-for="column in roster.preview?.columns" :key="column" :value="column" :label="(column)" />
              </TSelect>
            </label>
            <AppButton variant="secondary" :disabled="busy" :loading="roster.importState === 'previewing'" loading-label="正在重新比对" @click="applyMapping">重新比对</AppButton>
          </div>
          <FeedbackBanner v-if="mappingChanged" tone="warning" description="列对应已更改，下方仍是上次结果。请重新比对。" action-label="还原列对应" @action="restoreMapping" />
          <FeedbackBanner v-else-if="roster.preview.issues.length" tone="warning" :description="roster.preview.issues.join('。')" />
          <div v-if="roster.preview.rows.length" class="student-import__counts">
            <StatusBadge v-for="operation in countedOperations" :key="operation" :tone="operationTones[operation]" :label="`${operationLabels[operation]} ${roster.preview.counts[operation]}`" />
            <TCheckbox v-if="roster.preview.counts.unchanged" class="settings-check" v-model="onlyChanges">只看有变化的行</TCheckbox>
          </div>
          <div v-if="visibleRows.length" class="student-import__preview"><table class="app-table app-table--sticky app-table--preview">
            <thead><tr><th><TCheckbox aria-label="全选可写入的行" :disabled="busy || mappingChanged || !selectable.length"
                :checked="!!selectable.length && selected.size === selectable.length"
                :indeterminate="selected.size > 0 && selected.size < selectable.length" @change="toggleAll" /></th><th class="is-num">行号</th><th>学号</th><th>姓名</th><th>班级</th><th>变化</th><th>说明</th></tr></thead>
            <tbody><tr v-for="row in visibleRows" :key="row.source_row" data-testid="import-preview-row">
              <td><TCheckbox :aria-label="`选择源文件第 ${row.source_row} 行`" :checked="selected.has(row.source_row)" :disabled="!row.selectable || busy || mappingChanged" @change="checked => { previousSelection = null; roster.toggleImportRow(row.source_row, checked) }" /></td>
              <td class="is-num">{{ row.source_row }}</td><td>{{ row.student_code || '—' }}</td><td>{{ row.name || '—' }}</td><td>{{ formatClassName(row.class_name) }}</td>
              <td><StatusBadge :tone="operationTones[row.operation]" :label="operationLabels[row.operation]" /></td><td>
                <template v-if="row.operation === 'update' && row.existing">
                  <span v-if="row.existing.name !== row.name">原姓名 {{ row.existing.name }} </span>
                  <span v-if="row.existing.class_name !== row.class_name">原班级 {{ formatClassName(row.existing.class_name) }}</span>
                </template>
                {{ row.issues.join('。') }}
              </td>
            </tr></tbody>
          </table></div>
          <StatePanel v-else-if="roster.preview.rows.length" kind="empty" compact title="名单没有变化" description="取消勾选「只看有变化的行」可查看全部记录。" />
          <StatePanel v-else-if="!roster.preview.issues.length" kind="empty" compact title="文件中没有学生记录" description="检查表头下方是否有数据，也可以换一个文件。" />
        </template>
        <StatePanel v-else-if="roster.importState === 'previewing'" kind="loading" compact title="正在比对名单…" />
        <StatePanel v-if="roster.errorMessage && !roster.preview" kind="error" compact title="无法预览名单" :description="roster.errorMessage" retry-label="重试" @retry="applyMapping" />
        <FeedbackBanner v-else-if="roster.errorMessage" tone="error"
          :description="commitFailed ? '写入结果暂时无法确认。请重新比对，核对变化后再操作。' : roster.errorMessage" />
    <template #footer>
          <span v-if="roster.preview" class="settings-note" role="status">{{ mappingChanged || roster.importState === 'conflict' || roster.importState === 'error' ? '请先重新比对' : selectable.length ? `已选 ${selected.size} / ${selectable.length} 行，确认后才会写入。` : '没有可写入的行' }}</span>
          <AppButton v-if="previousSelection" variant="ghost" :disabled="busy" @click="restoreSelection">撤销全选操作</AppButton>
          <AppButton variant="secondary" :disabled="roster.importState === 'committing'" @click="open = false">取消</AppButton>
          <AppButton v-if="roster.preview" variant="primary" data-action="commit-import" :disabled="!canWrite"
            :loading="roster.importState === 'committing'" loading-label="正在写入学生名单" @click="commit">写入名单（{{ roster.selectedImportRows.length }} 人）</AppButton>
    </template>
  </AppDialog>
</template>
