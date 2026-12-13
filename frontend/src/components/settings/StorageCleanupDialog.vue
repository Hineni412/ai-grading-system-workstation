<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import AppDialog from '../design-system/AppDialog.vue'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { storageApi, type StorageCleanupSummary } from '../../api/ops'
import { formatBytes } from '../../lib/format'

const props = defineProps<{ category: string; label: string }>()
const emit = defineEmits<{ close: []; done: [message: string] }>()
const summary = ref<StorageCleanupSummary | null>(null)
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const cancelButton = ref<InstanceType<typeof AppButton>>()
function focusCancel(event: Event) {
  if (!cancelButton.value) return
  event.preventDefault()
  cancelButton.value.focus()
}
const controller = new AbortController()
const explanation = computed(() => ({
  cache: '缓存是为加快打开速度保存的计算结果。清理后不影响成绩、题目和报告，相关页面首次打开会稍慢，系统会自动重建。',
  reports: '只清理可以重新导出的成绩表、PDF、Word 等副本；报告正文和历史恢复资料保留。需要时可重新导出，不会再次调用 AI。',
  update_copies: '只清理已结束操作留下的旧数据库副本；最近一次、失败或未结束操作的副本保留。',
}[props.category] ?? ''))
function message(reason: unknown): string { return reason instanceof Error ? reason.message : '暂时无法完成，请重试。' }
async function load() {
  if (busy.value || loading.value) return
  loading.value = true
  error.value = ''
  summary.value = null
  try { summary.value = await storageApi.getCleanupSummary(props.category, controller.signal) }
  catch (reason) { if (!controller.signal.aborted) error.value = message(reason) }
  finally { loading.value = false }
}
async function clear() {
  if (busy.value || loading.value || error.value || !summary.value?.deletable_count) return
  busy.value = true; error.value = ''
  try {
    const result = await storageApi.clearCategory(props.category)
    let text = `已清理 ${result.deleted_files} 项，腾出 ${formatBytes(result.freed_bytes)}。`
    if (result.skipped.length) text += `${result.skipped.length} 项正在使用或不可写，已保留。`
    emit('done', text)
  } catch (reason) { error.value = message(reason) }
  finally { busy.value = false }
}
function close() { if (!busy.value) emit('close') }
onMounted(() => void load())
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <AppDialog :open="true" :title="`清理${label}`" :dismissible="!busy" class="settings-ops-dialog" @open-auto-focus="focusCancel" @update:open="value => { if (!value) close() }">
    <p v-if="explanation" class="settings-note">{{ explanation }}</p>
    <StatePanel v-if="error" compact kind="error" :title="summary ? '清理结果未确认' : '清理明细暂时无法读取'" :description="error" retry-label="重新统计" @retry="load" />
    <StatePanel v-else-if="loading" kind="loading" compact title="正在统计可清理的文件…" />
    <template v-else-if="summary">
      <p v-if="summary.deletable_count">可清理 <strong>{{ summary.deletable_count }} 项</strong>，腾出 <strong>{{ formatBytes(summary.deletable_bytes) }}</strong>。</p>
      <p v-else>当前没有可清理的文件。</p>
      <p v-for="item in summary.kept" :key="item.reason" class="settings-note">保留 {{ item.count }} 项（{{ formatBytes(item.bytes) }}）：{{ item.reason }}</p>
    </template>
    <template #footer>
      <AppButton ref="cancelButton" variant="secondary" :disabled="busy" @click="close">{{ summary && !summary.deletable_count ? '关闭' : '取消' }}</AppButton>
      <AppButton v-if="summary?.deletable_count && !error" variant="danger" :disabled="loading"
        :loading="busy" loading-label="正在清理" @click="clear">清理</AppButton>
    </template>
  </AppDialog>
</template>
