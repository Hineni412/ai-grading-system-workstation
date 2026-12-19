<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { RotateCw } from '@lucide/vue'
import type { AssemblyRecord } from '../../api/assembly'
import { useAssemblyStore } from '../../stores/assembly'
import { useConfirm } from '../../composables/useConfirm'
import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '../ui/sheet'

const emit = defineEmits<{ close: []; restored: [] }>()
const assembly = useAssemblyStore()
const { confirm } = useConfirm()
const recordFilter = ref('')
const recordAction = ref<{ id: string; type: 'delete' | 'restore' } | null>(null)
const recordNotice = ref('')
const recordSearch = ref<HTMLInputElement | null>(null)
const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short', hour12: false })
function recordDate(value: string) {
  const date = new Date(value)
  return Number.isFinite(date.getTime()) ? dateFormat.format(date) : ''
}
const filteredRecords = computed(() => {
  const text = recordFilter.value.trim().toLocaleLowerCase()
  return text ? assembly.records.filter(record =>
    [record.title, record.filename].some(value => value.toLocaleLowerCase().includes(text))) : assembly.records
})
function resetRecordFilter() {
  recordFilter.value = ''
  recordSearch.value?.focus()
}
async function refreshRecords() {
  recordNotice.value = ''
  const previousError = assembly.recordsState === 'error' ? assembly.message : ''
  await assembly.loadRecords()
  if (previousError && assembly.recordsState !== 'error' && assembly.saveState === 'idle'
    && assembly.message === previousError) assembly.message = ''
}
onMounted(refreshRecords)

async function restoreRecord(recordId: string) {
  if (recordAction.value || !await confirm({
    title: '恢复这份试卷？',
    message: '恢复后，组卷篮当前的题目和设置将被替换。',
    confirmLabel: '恢复',
  })) return
  recordAction.value = { id: recordId, type: 'restore' }
  recordNotice.value = ''
  try {
    if (await assembly.restoreRecord(recordId)) {
      emit('restored')
      emit('close')
    }
  } finally {
    recordAction.value = null
  }
}

async function deleteRecord(record: AssemblyRecord): Promise<void> {
  if (recordAction.value) return
  const confirmed = await confirm({
    title: '删除这条导出记录？',
    message: `将删除“${record.title || record.filename}”的导出记录。已下载到其他位置的文件不受影响。`,
    confirmLabel: '删除',
    danger: true,
  })
  if (!confirmed) return
  recordAction.value = { id: record.id, type: 'delete' }
  recordNotice.value = ''
  try {
    if (await assembly.deleteRecord(record.id)) {
      recordNotice.value = '已删除这条导出记录。'
      recordSearch.value?.focus({ preventScroll: true })
    }
  } finally {
    recordAction.value = null
  }
}
</script>

<template>
  <Sheet open @update:open="!$event && emit('close')">
    <SheetContent class="assembly-history" :aria-describedby="'assembly-history-description'">
      <SheetHeader class="assembly-history__heading">
        <SheetTitle as="h2">历史导出记录</SheetTitle>
        <SheetDescription id="assembly-history-description">恢复会用当时的试题和设置替换当前草稿。</SheetDescription>
      </SheetHeader>
      <section class="assembly-record-section">
        <header>
          <label v-if="assembly.records.length || recordFilter" class="assembly-history__search">
            <input ref="recordSearch" v-model="recordFilter" type="search" class="app-input"
              placeholder="搜索试卷标题或文件名" aria-label="搜索试卷标题或文件名"
              @keydown.esc="event => { if (recordFilter) { event.preventDefault(); event.stopPropagation(); resetRecordFilter() } }">
          </label>
          <span v-if="assembly.recordsState === 'ready'" role="status">{{ filteredRecords.length }} 条</span>
          <AppButton variant="secondary" size="small" :loading="assembly.recordsState === 'loading'"
            :disabled="Boolean(recordAction)" loading-label="正在刷新" @click="refreshRecords">
            <template #leading><RotateCw :size="15" aria-hidden="true" /></template>刷新
          </AppButton>
          <FeedbackBanner v-if="assembly.message && assembly.recordsState !== 'error'" tone="error" :description="assembly.message" />
          <FeedbackBanner v-else-if="recordNotice" tone="success" :description="recordNotice" />
        </header>
        <StatePanel v-if="assembly.recordsState === 'loading'" kind="loading" title="正在读取导出记录…" compact />
        <StatePanel v-else-if="assembly.recordsState === 'error'" kind="error" title="导出记录暂时无法读取。" compact retry-label="重新读取" @retry="refreshRecords" />
        <ul v-else-if="filteredRecords.length" class="assembly-records">
          <li v-for="record in filteredRecords" :key="record.id">
            <div>
              <strong>{{ record.title || '未命名试卷' }}</strong>
              <span v-if="record.source === 'ai'" class="assembly-record-source">AI 组卷</span>
              <span>
                <template v-if="recordDate(record.created_at)">{{ recordDate(record.created_at) }} · </template>{{ record.question_count }} 题 ·
                {{ record.export_format === 'docx' ? 'Word' : record.export_format.toUpperCase() }} ·
                {{ record.include_answer ? '含答案' : '不含答案' }}
              </span>
              <small>{{ record.filename }}</small>
            </div>
            <div>
              <AppButton :as="'a'" variant="secondary" size="small" :href="record.download_url">下载</AppButton>
              <AppButton variant="secondary" size="small" :disabled="Boolean(recordAction) || assembly.saveState === 'saving'"
                :loading="recordAction?.id === record.id && recordAction.type === 'restore'" loading-label="正在恢复"
                @click="restoreRecord(record.id)">恢复</AppButton>
              <AppButton class="is-danger" variant="ghost" size="small" :disabled="Boolean(recordAction)"
                :loading="recordAction?.id === record.id && recordAction.type === 'delete'" loading-label="正在删除"
                @click="deleteRecord(record)">删除</AppButton>
            </div>
          </li>
        </ul>
        <StatePanel v-else-if="assembly.records.length" kind="empty" title="没有匹配的导出记录" compact>
          <template #actions><AppButton size="small" @click="resetRecordFilter">清空搜索</AppButton></template>
        </StatePanel>
        <StatePanel v-else kind="empty" title="还没有导出记录" description="这里只显示已归档的导出文件。当前试卷可在标题菜单中保存副本。" compact />
      </section>
    </SheetContent>
  </Sheet>
</template>
