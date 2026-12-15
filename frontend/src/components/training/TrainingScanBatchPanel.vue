<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Option as TOption } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, toRef, watch } from 'vue'
import type { PersonalizedPaperInstance, TrainingPaperItemPosition, TrainingPointState } from '../../api/training'
import { trainingApi } from '../../api/training'
import { useTrainingReturn } from '../../features/training/use-training-return'
import { actionable, batchLabel, initialSelection, nextPending, returnPhase, type InitialFocus, type ReturnPhase, type ReturnRow } from '../../features/training/training-return'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AppButton from '../design-system/AppButton.vue'
import TrainingReturnStart from './TrainingReturnStart.vue'
import TrainingReturnSummary from './TrainingReturnSummary.vue'
import TrainingReturnQueue from './TrainingReturnQueue.vue'
import TrainingAnswerSheet from './TrainingAnswerSheet.vue'
import TrainingPointLedger from './TrainingPointLedger.vue'
import TrainingCostConfirmDialog from './TrainingCostConfirmDialog.vue'
import AppDialog from '../design-system/AppDialog.vue'
const props = defineProps<{ instances: PersonalizedPaperInstance[]; initialFocus?: InitialFocus }>()
const emit = defineEmits<{ openDraft: [id: string]; progressChange: [value: { received: number; total: number; completed: boolean; phase: ReturnPhase | null }]; focusConsumed: [] }>()
const controller = useTrainingReturn(toRef(props, 'instances'), toRef(props, 'initialFocus'))
const { batch, batches, records, notes, rows, selectedId, selected, busy, historyLoaded, message, errorMessage, bulk } = controller
const root = ref<HTMLElement | null>(null)
const ledger = ref<InstanceType<typeof TrainingPointLedger> | null>(null)
async function focusPending() { await nextTick(); ledger.value?.focusPending() }
function focusStage(kind: InitialFocus): void {
  if (!rows.value.length) return
  selectRow(initialSelection(rows.value, kind))
}
defineExpose({ focusPending, focusStage })
const expectedStudents = computed(() => new Set(props.instances.filter(instance => instance.status === 'frozen').map(instance => instance.student_id)).size)
const queueFilter = ref('all'), countFilter = ref(''), supplement = ref(false)
const filteredRows = computed(() => rows.value.filter(r => countFilter.value ? r.stage === countFilter.value : queueFilter.value === 'pending' ? actionable(r) : queueFilter.value === 'done' ? r.stage === 'done' : true))
const nextId = computed(() => nextPending(rows.value, selectedId.value))
const hasNext = computed(() => Boolean(nextId.value && nextId.value !== selectedId.value))
const nextInLedger = computed(() => {
  const stage = selected.value?.stage
  return hasNext.value && (stage === 'review' || stage === 'update' || stage === 'done')
})
const confirmation = ref<{ batch: boolean; retry: boolean; list: Array<{ submission_id: string; revision: number }>; names: string[] } | null>(null)
const manualConfirm = ref<ReturnRow['submission']>(undefined)
function askManual() {
  const s = selected.value?.submission
  if (busy.value || bulk.value || !s || s.revision < 1) return
  manualConfirm.value = s
}
async function confirmManual() {
  const s = manualConfirm.value
  manualConfirm.value = undefined
  if (s && selected.value?.submission === s && selected.value.stage === 'unjudged') await controller.assess(s, 'manual')
}
const positionCache = new Map<string, TrainingPaperItemPosition[]>()
const sheetJump = ref<{ page: number; y: number; seq: number } | null>(null)
const positionMessage = ref('')
let positionRequest: AbortController | undefined
function resetJump() {
  positionRequest?.abort()
  sheetJump.value = null
  positionMessage.value = ''
}
watch(selectedId, resetJump, { flush: 'sync' })
onBeforeUnmount(resetJump)
function turnPage(n: number) {
  resetJump()
  if (selected.value?.record) selected.value.record.page = n
}
async function viewInSheet(order: number) {
  const instanceId = selected.value?.submission?.paper_instance_id
  if (!instanceId) return
  positionRequest?.abort()
  positionMessage.value = ''
  const request = new AbortController()
  positionRequest = request
  if (!positionCache.has(instanceId)) {
    try {
      const { items } = await trainingApi.paperInstanceItemPositions(instanceId, request.signal)
      if (request.signal.aborted) return
      positionCache.set(instanceId, items)
    } catch {
      if (!request.signal.aborted) positionMessage.value = '定位失败，请重试或按页码查看。'
      return
    }
  }
  const position = (positionCache.get(instanceId) ?? []).find(item => item.item_order === order)
  if (!position) {
    positionMessage.value = `第 ${order} 题暂无定位信息，请按页码查看。`
    return
  }
  if (selected.value?.record) selected.value.record.page = position.page_number
  sheetJump.value = { page: position.page_number, y: position.y_ratio, seq: (sheetJump.value?.seq ?? 0) + 1 }
}
watch(batch, () => {
  countFilter.value = ''
  queueFilter.value = 'all'
  supplement.value = false
  confirmation.value = null
  manualConfirm.value = undefined
  resetJump()
})
watch([batch, records, historyLoaded], () => {
  const submissions = batch.value?.submissions.filter(s => s.status !== 'cancelled') ?? []
  emit('progressChange', { received: submissions.filter(s => s.status === 'ready').length, total: submissions.length,
    completed: submissions.length > 0 && rows.value.filter(r => r.submission && r.stage !== 'cancelled').every(r => r.stage === 'done'),
    phase: returnPhase(rows.value, expectedStudents.value) })
}, { deep: true })
let consumed = false
watch(selectedId, id => { if (id && props.initialFocus && !consumed) { consumed = true; emit('focusConsumed') } })
watch(historyLoaded, loaded => { if (loaded && !rows.value.length && props.initialFocus && !consumed) { consumed = true; emit('focusConsumed') } })
function snapshot(list: ReturnRow[]) { return list.filter(r => r.submission).map(r => ({ submission_id: r.submission!.submission_id, revision: r.submission!.revision })) }
function askAssessment(isBatch: boolean, retry = false) {
  if (busy.value || bulk.value) return
  const list = isBatch ? rows.value.filter(r => r.stage === 'unjudged') : selected.value ? [selected.value] : []
  if (!list.length || list.some(r => r.record?.busy || r.record?.loading)) return
  confirmation.value = { batch: isBatch, retry, list: snapshot(list), names: list.map(r => r.submission?.student_name || r.submission?.student_code || r.submission?.student_id || '') }
}
async function confirmAssessment() {
  const pending = confirmation.value
  confirmation.value = null
  if (!pending) return
  if (pending.batch) await controller.runBulk('assess', pending.list)
  else {
    const item = pending.list[0], row = rows.value.find(r => r.id === item?.submission_id && r.submission?.revision === item?.revision)
    if (row?.submission && (pending.retry ? ['failed', 'cancelled'].includes(row.record?.assessment?.status ?? '') : row.stage === 'unjudged')) await controller.assess(row.submission, pending.retry ? 'retry' : 'assess')
  }
}
function publishBatch() { void controller.runBulk('publish', snapshot(rows.value.filter(r => r.stage === 'update'))) }
function matchQueue() {
  if (!filteredRows.value.some(row => row.id === selectedId.value)) selectedId.value = filteredRows.value[0]?.id ?? ''
}
function filterCount(value: string) {
  countFilter.value = countFilter.value === value ? '' : value
  queueFilter.value = 'all'
  matchQueue()
}
function filterQueue(value: string) {
  queueFilter.value = value
  countFilter.value = ''
  matchQueue()
}
function selectRow(id: string) {
  if (!id) return
  showSelectedInQueue(id)
  selectedId.value = id
}
function showSelectedInQueue(id: string) {
  if (!filteredRows.value.some(row => row.id === id)) {
    countFilter.value = ''
    queueFilter.value = 'all'
  }
}
function selectNext() {
  if (!hasNext.value) return
  selectRow(nextId.value)
}
watch([selectedId, () => selected.value?.stage], ([id, stage]) => {
  if (id && stage) showSelectedInQueue(id)
})
function query() {
  const row = selected.value
  if (row?.submission) void (row.stage === 'running' ? controller.queryResult(row.submission) : controller.loadSubmission(row.submission))
}
function keydown(event: KeyboardEvent) {
  if (root.value?.checkVisibility && !root.value.checkVisibility()) return
  if (manualConfirm.value || confirmation.value || event.isComposing || event.ctrlKey || event.altKey || event.metaKey || event.defaultPrevented) return
  const target = event.target as HTMLElement
  if (target.closest('input,select,textarea,[contenteditable="true"],dialog,[role="dialog"],[role="alertdialog"],[role="combobox"],[role="listbox"],[role="menu"],.point-menu,.app-select')) return
  const lower = event.key.toLowerCase()
  if (lower === 'j' || lower === 'k') {
    const list = filteredRows.value, index = list.findIndex(r => r.id === selectedId.value)
    if (!list.length) return
    selectedId.value = list[(index + (lower === 'j' ? 1 : -1) + list.length) % list.length]!.id
    event.preventDefault(); return
  }
  const point = target.closest<HTMLElement>('[data-point-key]')
  if (event.key === 'Tab' && point && target === point && point.dataset.pending === 'true') {
    const points = [...(root.value?.querySelectorAll<HTMLElement>('.return-ledger [data-pending="true"]') ?? [])]
    const next = points[points.indexOf(point) + (event.shiftKey ? -1 : 1)]
    if (!next) return
    const body = next.closest<HTMLElement>('.return-ledger__body')
    if (body) body.scrollTop += next.getBoundingClientRect().top - body.getBoundingClientRect().top - 8
    next.focus({ preventScroll: true }); event.preventDefault(); return
  }
  if (!event.repeat && ['1', '2', '3'].includes(event.key) && selected.value?.submission && !selected.value.record?.busy && !busy.value && !bulk.value) {
    const state = ({ '1': 'met', '2': 'not_met', '3': 'unreadable' } as Record<string, TrainingPointState>)[event.key]!
    const button = point?.querySelector<HTMLButtonElement>(`[data-final-state="${state}"]`)
    if (button && !button.disabled) { event.preventDefault(); button.click() }
  }
}
onMounted(() => window.addEventListener('keydown', keydown))
onBeforeUnmount(() => window.removeEventListener('keydown', keydown))
</script>
<template>
  <section ref="root" class="training-scan-panel" aria-label="答卷回收与批改">
    <div class="app-notice-group">
      <TrainingReturnSummary v-if="batch" :batch="batch" :batches="batches" :rows="rows" :busy="busy" :bulk="bulk" :filter="countFilter" :supplement="supplement" :single-ready="selected?.stage === 'update'" @batch="controller.openBatch" @refresh="controller.openBatch(batch.batch_id)" @filter="filterCount" @supplement="supplement = !supplement" @assess="askAssessment(true)" @publish="publishBatch" @issue="selectRow(rows.find(r => r.stage === 'issue')?.id ?? '')" @stop="controller.stopRemaining" />
      <div v-else-if="batches.length" class="return-history"><TSelect v-select-input class="app-select" aria-label="扫描批次" value="" :disabled="busy" @change="controller.openBatch($event as string)"><TOption value="" label="新建批次" /><TOption v-for="b in batches" :key="b.batch_id" :value="b.batch_id" :label="(batchLabel(b))" /></TSelect></div>
      <FeedbackBanner v-if="message" role="status" tone="info" :description="message" />
      <FeedbackBanner v-if="errorMessage" role="alert" tone="error" :description="errorMessage" />
    </div>
    <StatePanel v-if="!historyLoaded && busy" kind="loading" title="正在恢复扫描批次" compact />
    <AppButton v-else-if="!historyLoaded" variant="secondary" @click="controller.restoreBatches">重新读取批次</AppButton>
    <TrainingReturnStart v-else-if="!batch" :instances="instances" :busy="busy" @import="controller.importFiles" />
    <template v-if="batch">
      <TrainingReturnStart v-if="supplement" :instances="instances" :busy="busy" supplement @import="controller.importFiles" />
      <div class="return-workspace">
        <TrainingReturnQueue :rows="filteredRows" :selected-id="selectedId" :count="batch.submissions.length" :filter="queueFilter" :stage="countFilter" :has-next="Boolean(selected) && hasNext && !nextInLedger" @select="selectRow" @filter="filterQueue" @next="selectNext" />
        <TrainingAnswerSheet v-if="selected" :submission="selected.submission" :issue="selected.page" :pages="batch.pages" :current-page="selected.record?.page ?? 1" :jump="sheetJump" :hint="positionMessage" @page="turnPage" />
        <StatePanel v-else-if="busy" kind="loading" title="正在读取答卷" compact />
        <StatePanel v-else-if="rows.length" kind="empty" title="没有符合筛选条件的答卷" compact>
          <template #actions><AppButton variant="secondary" @click="filterQueue('all')">查看全部</AppButton></template>
        </StatePanel>
        <StatePanel v-else kind="empty" title="这个批次还没有答卷" description="点击上方「补传答卷」导入扫描文件。" compact />
        <TrainingPointLedger v-if="selected" ref="ledger" :row="selected" :batch="batch" :paper="instances.find(p => p.paper_instance_id === selected?.submission?.paper_instance_id)" :busy="busy || Boolean(bulk)" :notes="notes" :has-next="nextInLedger"
          @lock="(q, p, state) => selected?.submission && controller.lockPoint(selected.submission, q, p, state)" @note="(key, value) => notes[key] = value"
          @only-pending="value => { if (selected?.record) selected.record.onlyPending = value }" @view="value => { if (selected?.record) selected.record.view = value }"
          @view-in-sheet="viewInSheet"
          @assess="kind => kind === 'manual' ? askManual() : askAssessment(false, kind === 'retry')" @recover="selected.submission && controller.assess(selected.submission, 'recover')" @query="query"
          @publish="selected.submission && controller.syncEvidence(selected.submission)" @cancel="selected.submission && controller.cancelSubmission(selected.submission)" @next="selectNext"
          @replay="selected.submission && controller.replayEvidence(selected.submission)" @withdraw="selected.submission && controller.syncEvidence(selected.submission, 'withdraw')"
          @resolve="(action, id, n) => selected?.page && controller.resolve(selected.page, action, id, n)" @open-draft="emit('openDraft', $event)" />
      </div>
    </template>
    <TrainingCostConfirmDialog v-if="confirmation" :names="confirmation.names" :retry="confirmation.retry" :batch="confirmation.batch" @close="confirmation = null" @confirm="confirmAssessment" />
    <AppDialog :open="Boolean(manualConfirm)" title="改为人工判定" @update:open="(value: boolean) => { if (!value) manualConfirm = undefined }">
      <strong>{{ manualConfirm?.student_name || manualConfirm?.student_code || manualConfirm?.student_id }}</strong>
      <p>不调用模型、不产生费用。开始后，这一份答卷不能再请求模型判定；请对照原卷逐点点选。</p>
      <template #footer>
        <AppButton variant="secondary" @click="manualConfirm = undefined">取消</AppButton>
        <AppButton variant="primary" @click="confirmManual">开始人工判定</AppButton>
      </template>
    </AppDialog>
  </section>
</template>
<style scoped>
.training-scan-panel{min-width:0;display:flex;flex-direction:column;gap:var(--space-3)}
.return-workspace{display:grid;grid-template-columns:clamp(176px,15vw,224px) minmax(0,1fr) minmax(0,42%);gap:var(--space-3);height:max(460px,calc(100dvh - 220px));min-height:0}
.training-scan-panel :deep(.return-summary), .return-history { flex: 1 1 auto; min-width: 0; }
.return-history .app-select{max-width:420px;width:100%}
.return-workspace>.state-panel{grid-column:2/-1;align-self:center}
@media(min-width:1024px) and (max-width:1119px){.return-workspace{grid-template-columns:180px minmax(0,1fr);grid-template-rows:minmax(0,45%) minmax(0,55%);height:max(660px,calc(100dvh - 230px))}.return-workspace>:first-child{grid-row:1/3}.return-workspace>:nth-child(2){max-height:55vh}.return-workspace>:nth-child(3){grid-column:2}}
@media(max-width:1023px){.return-workspace{display:flex;flex-direction:column;height:auto}.return-workspace>:nth-child(2){max-height:55vh;min-height:220px}.return-workspace>:nth-child(3){min-height:300px}}
</style>
