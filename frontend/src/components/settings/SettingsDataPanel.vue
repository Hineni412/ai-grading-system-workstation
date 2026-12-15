<script setup lang="ts">
import { preferredScrollBehavior } from '../../lib/utils'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Archive, ChevronRight, FileStack, RefreshCw, Trash2 } from '@lucide/vue'
import AppDialog from '../design-system/AppDialog.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StorageSpacePanel from './StorageSpacePanel.vue'
import StorageCleanupDialog from './StorageCleanupDialog.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import { opsApi, storageApi, type StorageOverview, type StorageSession, type SessionOriginals, type OpsBackupItem } from '../../api/ops'
import { ApiError } from '../../api/errors'
import { TERMINAL_JOB_STATUSES } from '../../api/jobs'
import { useOpsStore } from '../../stores/ops'
import { formatBytes } from '../../lib/format'
import { useJobStore } from '../../stores/jobs'

const ops = useOpsStore()
const jobs = useJobStore()
const storage = ref<StorageOverview | null>(null)
const loading = ref(false)
const error = ref('')
const storageError = ref('')
const originalsError = ref('')
const originalsNotice = ref('')
const restoringBackup = ref<OpsBackupItem>()
const checking = ref(false)
const cancelButton = ref<InstanceType<typeof AppButton>>()
const restoreList = ref<HTMLElement>()
const refreshListButton = ref<InstanceType<typeof AppButton>>()
const pickingBlocked = computed(() => busy.value || ops.hasBlockingOperation || ops.resultUnknown || ops.backupsLoading || !!ops.backupsError)
const dialogLocked = computed(() => busy.value || ops.submitting || ops.preflightLoading || checking.value)
const backupProgress = computed(() => {
  if (ops.preflightLoading) return restoringBackup.value && dialog.value === 'restore-pick' ? '正在核对备份…' : '正在检查备份条件…'
  if (ops.submitting) return '正在提交…'
  return ops.activeJob?.detail || '正在准备…'
})
const previousSelection = ref<number[] | null>(null)
let storageGeneration = 0
let backupScroll = 0
let returnAction = ''
let opener: HTMLElement | null = null
const notice = ref('')
const position = defineModel<{ top: number; table: number; ids: number[] }>('position')
const originalsTable = ref<HTMLElement>()
const selected = ref<number[]>(position.value?.ids ?? [])
const backupToDelete = ref<OpsBackupItem | null>(null)
const dialog = ref<'free' | 'release' | 'clear' | 'legacy' | 'restore' | 'restore-pick' | 'backup-delete' | null>(null)
const freeTarget = ref<{ row: StorageSession; snapshot: SessionOriginals } | null>(null)
const dialogReturn = ref(false)
const targets = ref<Array<{ row: StorageSession; snapshot: SessionOriginals }>>([])
const phrase = ref('')
const busy = ref(false)
const dialogError = ref('')
const progress = ref('')
const controller = new AbortController()
let finalizedJobVersion = ''
const cleanupCategory = ref<{ key: string; label: string } | null>(null)
const originalsHeading = ref<HTMLElement | null>(null)
function openCleanup(category: { key: string; label: string }) { cleanupCategory.value = category }
async function cleanupDone(text: string) {
  cleanupCategory.value = null
  notice.value = text
  await filesChanged()
}
async function filesChanged() {
  await Promise.all([refreshStorage(), ops.refreshBackups(opsApi)])
}
async function refreshOriginals() {
  originalsError.value = ''
  await refreshStorage()
}
const originalsOpen = ref(false)
const examBytes = computed(() => storage.value?.sessions.reduce((sum, row) => sum + row.scan_bytes + row.page_bytes, 0) ?? 0)
const originalsBytes = computed(() => storage.value?.categories.find(item => item.key === 'originals')?.bytes ?? examBytes.value)
let tableTop = position.value?.table ?? 0
watch(originalsOpen, open => {
  if (!open) tableTop = originalsTable.value?.scrollTop ?? tableTop
})
watch(originalsTable, element => {
  if (element) element.scrollTop = tableTop
}, { flush: 'post' })
function goOriginals() {
  originalsError.value = ''
  originalsNotice.value = ''
  originalsOpen.value = true
}
async function manageAi() {
  await nextTick()
  const heading = document.getElementById('model-accounts-title')
    ?? document.querySelector<HTMLElement>('.settings-model-feedback button')
  heading?.scrollIntoView({ behavior: preferredScrollBehavior(), block: 'start' })
  heading?.focus({ preventScroll: true })
}
const reasons: Record<string, string> = { before_exam: '考试前', before_update: '更新前', before_apply: '应用前', before_import: '导入前', before_restore: '恢复前', manual: '手动备份', after_exam: '考试后', database_automatic: '数据库快照', unknown: '未记录' }
const zipBackups = computed(() => ops.backups.filter(item => item.kind === 'zip'))
const latest = computed(() => zipBackups.value[0])
const clearableBytes = computed(() => (storage.value?.sessions ?? []).filter(row => row.can_clear).reduce((sum, row) => sum + row.clear_bytes, 0))
const selectedRows = computed(() => storage.value?.sessions.filter(row => selected.value.includes(row.session_id)) ?? [])
const selectableRows = computed(() => storage.value?.sessions.filter(row => row.can_release_scans || row.can_clear) ?? [])
const canReleaseBatch = computed(() => selectedRows.value.length > 0 && selectedRows.value.every(row => row.can_release_scans))
const canClearBatch = computed(() => selectedRows.value.length > 0 && selectedRows.value.every(row => row.can_clear))
const selectedEstimate = computed(() => {
  const count = selectedRows.value.length
  if (!count) return clearableBytes.value ? `最多可腾出 ${formatBytes(clearableBytes.value)}` : ''
  const parts = [`已选 ${count} 场`]
  const sum = (key: 'release_bytes' | 'clear_bytes') => formatBytes(selectedRows.value.reduce((total, row) => total + row[key], 0))
  if (canReleaseBatch.value) parts.push(`删除 PDF 可腾出 ${sum('release_bytes')}`)
  if (canClearBatch.value) parts.push(`删除答卷图片可腾出 ${sum('clear_bytes')}`)
  if (!canReleaseBatch.value && !canClearBatch.value) parts.push('所选考试可清理的内容不同，请分别选择')
  return parts.join(' · ')
})
const backupRunning = computed(() => ops.preflightLoading || ops.submitting || Boolean(ops.activeJob && !TERMINAL_JOB_STATUSES.has(ops.activeJob.status)))
const backupSucceeded = computed(() => ops.activeJob?.job_type === 'ops_backup' && ops.activeJob.status === 'succeeded')
const backupDownloadAvailable = computed(() => backupSucceeded.value && typeof ops.activeJob?.result.download_url === 'string')
const unknownResultInDialog = computed(() => dialog.value === 'restore-pick' || dialog.value === 'clear')
const unknownResultNotice = {
  tone: 'error',
  title: '提交结果未知',
  description: '请刷新状态，不要重复操作。',
  actionLabel: '刷新状态',
} as const
const outcome = computed(() => {
  const messages = { prepared: '恢复已准备好，重启应用后生效。', restart_required: '恢复已准备好，重启应用后生效。', applying: '正在应用恢复，现在不能撤销，请等待结果。', applied: '恢复已生效。', rolled_back: '恢复未生效，系统已回退并保留原有数据。', failed: '恢复失败，未确认生效，请先刷新状态。', cancelled: '待执行恢复已撤销。' }
  return ops.operationState ? messages[ops.operationState.status] : ''
})
const freeOptions = computed(() => {
  const snap = freeTarget.value?.snapshot
  if (!snap) return { scans: false, clear: false }
  const state = snap.originals_state
  return {
    scans: snap.scan_bytes > 0 && state !== 'clearing' && state !== 'cleared',
    clear: state !== 'cleared',
  }
})
const dialogTitle = computed(() => {
  const name = targets.value.length === 1 ? `「${targets.value[0]!.row.name}」` : `所选 ${targets.value.length} 场考试`
  if (dialog.value === 'free') return `「${freeTarget.value?.row.name ?? ''}」· 腾出空间`
  return dialog.value === 'release' ? `删除${name}的扫描 PDF？` : dialog.value === 'clear' ? `删除${name}的答卷图片？` : dialog.value === 'legacy' ? '清理旧批注图？' : dialog.value === 'backup-delete' ? '删除这份备份？' : dialog.value === 'restore' ? '从备份恢复' : '备份管理'
})
const uncoveredCount = computed(() => targets.value.filter(target => !target.snapshot.backup_covers_originals).length)
const freedEstimate = computed(() => targets.value.reduce((sum, t) => sum + (dialog.value === 'release' ? t.snapshot.release_bytes : t.snapshot.clear_bytes), 0))
const canSubmitDialog = computed(() => {
  if (busy.value || checking.value || ops.submitting || ops.preflightLoading || dialogError.value) return false
  switch (dialog.value) {
    case 'clear': return targets.value.length > 0 && !backupRunning.value && !ops.resultUnknown && phrase.value === '确认清除'
    case 'release': return targets.value.length > 0
    case 'restore': return ops.preflight?.operation === 'restore' && phrase.value === '确认恢复' && !ops.resultUnknown
    case 'backup-delete': return !!backupToDelete.value && !ops.resultUnknown && !ops.hasBlockingOperation
    case 'legacy': return true
    default: return false
  }
})
function time(value: string | null | undefined) { return value ? value.replace('T', ' ').replace(/\.\d+.*$/, '').slice(0, 16) : '暂无' }
function message(reason: unknown) { return reason instanceof ApiError ? reason.message : reason instanceof Error ? reason.message : '操作暂时无法完成' }
function savedContent(row: Pick<StorageSession, 'originals_state' | 'scan_bytes'>): { text: string; tip: string | null } {
  if (row.originals_state === 'cleared') {
    return { text: '已清除 · 分数和报告保留', tip: '原卷图片已删除；分数、每题得分、作答识别、报告和老师改分保留。' }
  }
  if (row.originals_state === 'clearing') return { text: '清除未完成', tip: null }
  if (row.originals_state === 'scans_released') {
    return { text: '答卷图片 · 扫描 PDF 已删除', tip: '扫描 PDF 拆成每人答卷图片后，只用于重新扫描归卷。复核完成 7 天后系统会自动删除；查看原卷、AI 批改不受影响。' }
  }
  return { text: row.scan_bytes > 0 ? '扫描 PDF + 答卷图片' : '答卷图片', tip: null }
}
async function refreshStorage() {
  const generation = ++storageGeneration
  loading.value = true
  try {
    const value = await storageApi.getStorage(controller.signal)
    if (controller.signal.aborted || generation !== storageGeneration) return
    storage.value = value
    const ids = new Set(selectableRows.value.map(row => row.session_id))
    selected.value = selected.value.filter(id => ids.has(id))
    previousSelection.value = null
    storageError.value = ''
  } catch (reason) {
    if (!controller.signal.aborted && generation === storageGeneration) storageError.value = message(reason)
  } finally {
    if (generation === storageGeneration) loading.value = false
  }
}
function toggleAll(checked: boolean) {
  previousSelection.value = selected.value
  selected.value = checked ? selectableRows.value.map(row => row.session_id) : []
}
function toggleRow(id: number, checked: boolean) {
  previousSelection.value = null
  selected.value = checked ? [...selected.value, id] : selected.value.filter(value => value !== id)
}
function undoSelection() {
  if (previousSelection.value) selected.value = previousSelection.value
  previousSelection.value = null
}
function focusCancel(event?: Event) {
  if (!cancelButton.value) return
  event?.preventDefault()
  cancelButton.value.focus()
}
function rememberBackupRow() {
  backupScroll = restoreList.value?.scrollTop ?? 0
  const previousAction = document.activeElement instanceof HTMLElement ? document.activeElement : null
  returnAction = previousAction?.dataset.backupAction ?? ''
}
watch(dialog, async (current, previous) => {
  if (!originalsOpen.value && (!current || !previous)) return
  await nextTick()
  if (dialog.value !== current) return
  if (!current) {
    restoreOpener()
    return
  }
  if (current === 'restore-pick' && restoreList.value) {
    restoreList.value.scrollTop = backupScroll
    const trigger = Array.from(restoreList.value.querySelectorAll<HTMLButtonElement>('[data-backup-action]'))
      .find(button => button.dataset.backupAction === returnAction)
    if (trigger && !trigger.disabled) {
      trigger.focus({ preventScroll: true })
      return
    }
  }
  if (current === 'free') {
    const action = document.querySelector<HTMLButtonElement>(`.settings-free-card [data-free-action="${previous}"]`)
    if (action && !action.disabled) {
      action.focus()
      return
    }
  }
  focusCancel()
})
function restoreOpener(event?: Event) {
  const target = opener
  opener = null
  if (!target) return
  event?.preventDefault()
  if (target.isConnected && !target.matches(':disabled')) target.focus({ preventScroll: true })
  else originalsHeading.value?.focus({ preventScroll: true })
}
function closeDialog(value = false) {
  if (!value && !busy.value && !ops.submitting && !ops.preflightLoading && !checking.value) {
    if (!dialog.value) {
      originalsOpen.value = false
      return
    }
    dialog.value = null; phrase.value = ''; dialogError.value = ''
    freeTarget.value = null; dialogReturn.value = false
    targets.value = []
    backupToDelete.value = null
    restoringBackup.value = undefined
    if (ops.preflight?.operation === 'restore') ops.resetFlow()
  }
}
function cancelDialog() {
  if (dialog.value === 'backup-delete') {
    dialog.value = 'restore-pick'; dialogError.value = ''
    return
  }
  closeDialog()
}
async function beginFree(row: StorageSession) {
  if (busy.value) return
  opener = document.activeElement as HTMLElement
  busy.value = true; dialogError.value = ''; originalsError.value = ''; phrase.value = ''
  originalsNotice.value = ''
  progress.value = '正在核对原卷状态…'
  try {
    freeTarget.value = { row, snapshot: await storageApi.getOriginals(row.session_id) }
    dialogReturn.value = false
    dialog.value = 'free'
  } catch (reason) {
    opener = null
    originalsError.value = message(reason)
  }
  finally { busy.value = false; progress.value = '' }
}
function enterSubView(view: 'release' | 'clear') {
  const target = freeTarget.value
  if (!target) return
  dialogReturn.value = true; phrase.value = ''; dialogError.value = ''
  targets.value = [target]
  dialog.value = view
}
function backToFree() {
  if (busy.value) return
  dialog.value = 'free'; dialogReturn.value = false; phrase.value = ''; dialogError.value = ''
}
async function beginCleanup(mode: 'release' | 'clear', rows: StorageSession[]) {
  if (busy.value || rows.length === 0) return
  const refreshing = dialog.value === mode
  if (!refreshing) opener = document.activeElement as HTMLElement
  busy.value = true
  dialogError.value = ''
  originalsNotice.value = ''
  originalsError.value = ''
  phrase.value = ''
  try {
    const fetched: typeof targets.value = []
    for (const row of rows) {
      progress.value = `正在核对原卷状态 ${fetched.length + 1} / ${rows.length}`
      fetched.push({ row, snapshot: await storageApi.getOriginals(row.session_id) })
    }
    const blocked = fetched.filter(t => !(mode === 'release' ? t.snapshot.can_release_scans : t.snapshot.can_clear))
    if (blocked.length) throw new Error(blocked.map(t => `${t.row.name}：${t.snapshot.blocked_reason || '当前不能执行这项清理。'}`).join('；'))
    targets.value = fetched
    if (dialogReturn.value && fetched.length === 1) freeTarget.value = fetched[0]!
    dialog.value = mode
  } catch (reason) {
    if (refreshing) dialogError.value = message(reason)
    else {
      opener = null
      originalsError.value = message(reason)
    }
  } finally { busy.value = false; progress.value = '' }
}
async function refreshCleanup() {
  if (busy.value || checking.value) return
  checking.value = true
  try {
    if (dialog.value === 'backup-delete') {
      await ops.refreshBackups(opsApi)
      cancelDialog()
      return
    }
    await refreshStorage()
    if (dialog.value === 'release' || dialog.value === 'clear') {
      await beginCleanup(dialog.value, targets.value.map(t => t.row))
    } else if (dialog.value === 'legacy' && !storageError.value) {
      dialogError.value = ''
      dialog.value = null
    }
  } finally { checking.value = false }
}
async function finalizeTerminalJob() {
  const job = ops.activeJob
  if (!job || !TERMINAL_JOB_STATUSES.has(job.status)) return
  const version = `${job.id}:${job.status}:${job.updated_at}`
  if (version === finalizedJobVersion) return
  finalizedJobVersion = version
  if (job.status === 'succeeded' && job.job_type.endsWith('_prepare')) await ops.recoverTrackedOperation(opsApi)
  if (job.status === 'succeeded' && job.job_type === 'ops_backup') {
    // 备份期间原卷也可能变化。重新读取各场状态，校验完成前不能沿用之前的确认。
    const reviewing = dialog.value === 'clear' && !busy.value
    if (reviewing) checking.value = true
    try {
      await filesChanged()
      if (controller.signal.aborted) return
      if (reviewing && dialog.value === 'clear') {
        await beginCleanup('clear', targets.value.map(target => target.row))
      } else if (dialog.value === 'restore-pick') notice.value = '备份完成。'
    } finally {
      if (reviewing) checking.value = false
    }
  }
}
async function backup(full = false) {
  if (ops.hasBlockingOperation || ops.resultUnknown || dialogLocked.value) return
  notice.value = ''
  restoringBackup.value = undefined
  await ops.startPreflight({ operation: 'backup', reason: 'manual', scopes: ['grading'], full }, opsApi)
  if (ops.preflight?.operation === 'backup') await ops.submitConfirmed(opsApi)
  await finalizeTerminalJob()
}
async function refreshBackupStatus() {
  if (checking.value) return
  checking.value = true
  try {
    await jobs.initialize()
    await ops.initialize(opsApi)
    await finalizeTerminalJob()
  } finally { checking.value = false }
}
async function refreshBackupList() {
  if (ops.backupsLoading || dialogLocked.value) return
  await ops.refreshBackups(opsApi)
  await nextTick()
  if (dialog.value !== 'restore-pick' || document.activeElement !== document.body) return
  if (refreshListButton.value) refreshListButton.value.focus()
  else focusCancel()
}
function openRestorePicker() {
  if (busy.value || ops.hasBlockingOperation || ops.resultUnknown) return
  opener = null
  notice.value = ''
  phrase.value = ''; dialogError.value = ''
  dialog.value = 'restore-pick'
}
function backToRestorePick() {
  ops.resetFlow()
  phrase.value = ''
  restoringBackup.value = undefined
  dialog.value = 'restore-pick'
}
function backupReasonText(reason: string): string {
  return (reasons[reason] ?? '未记录').replace(/备份$/, '')
}
function beginDeleteBackup(item: OpsBackupItem) {
  rememberBackupRow()
  backupToDelete.value = item
  dialogError.value = ''
  dialog.value = 'backup-delete'
}
async function confirmDeleteBackup() {
  const item = backupToDelete.value
  if (!item || !canSubmitDialog.value) return
  busy.value = true; dialogError.value = ''
  try {
    const result = await opsApi.deleteBackup(item.filename)
    backupToDelete.value = null
    dialog.value = 'restore-pick'
    notice.value = `已删除备份，腾出 ${formatBytes(result.freed_bytes)}。`
    await ops.refreshBackups(opsApi)
    const active = ops.activeJob
    if (active?.job_type === 'ops_backup' && active.result.filename === item.filename) await jobs.refresh(active.id)
    await refreshStorage()
  } catch (reason) {
    if (backupToDelete.value) dialogError.value = message(reason)
    else error.value = message(reason)
  }
  finally {
    busy.value = false
    if (dialog.value === 'restore-pick') {
      await nextTick()
      focusCancel()
    }
  }
}
async function beginRestore(item: OpsBackupItem) {
  if (busy.value || ops.hasBlockingOperation || ops.resultUnknown) return
  rememberBackupRow()
  restoringBackup.value = item
  phrase.value = ''; dialogError.value = ''
  await ops.startPreflight({ operation: 'restore', backup_filename: item.filename }, opsApi)
  if (dialog.value === 'restore-pick' && ops.preflight?.operation === 'restore') dialog.value = 'restore'
}
function confirmWithEnter(event: KeyboardEvent) {
  if (event.isComposing || event.repeat || event.keyCode === 229) return
  event.preventDefault()
  if (canSubmitDialog.value) void submitDialog()
}
async function submitDialog() {
  if (!canSubmitDialog.value) return
  if (dialog.value === 'backup-delete') {
    await confirmDeleteBackup()
    return
  }
  if (dialog.value === 'restore') {
    await ops.submitConfirmed(opsApi)
    closeDialog()
    await finalizeTerminalJob()
    return
  }
  busy.value = true; dialogError.value = ''; notice.value = ''
  let freed = 0
  let kept = 0
  try {
    if (dialog.value === 'legacy') {
      freed = (await storageApi.clearLegacy()).freed_bytes
    } else {
      for (let index = 0; index < targets.value.length; index++) {
        const target = targets.value[index]!
        progress.value = `正在清理 ${index + 1} / ${targets.value.length} 场：${target.row.name}`
        try {
          const snapshot = await storageApi.getOriginals(target.row.session_id)
          if (snapshot.revision !== target.snapshot.revision && !(dialog.value === 'clear' && snapshot.originals_state === 'clearing')) throw new Error('考试状态已变化，请刷新后重新确认。')
          const result = dialog.value === 'release'
            ? await storageApi.releaseScans(target.row.session_id, snapshot.revision)
            : await storageApi.clearOriginals(target.row.session_id, snapshot.revision, phrase.value)
          freed += result.freed_bytes
          kept += result.kept_unrendered
        } catch (reason) { throw new Error(`${target.row.name}：${message(reason)}`) }
      }
    }
    const summary = `已腾出 ${formatBytes(freed)}。` + (kept ? `有 ${kept} 个文件还没拆成页面，已保留。` : '')
    if (dialog.value === 'legacy') notice.value = summary
    else {
      originalsNotice.value = summary
      selected.value = selected.value.filter(id => !targets.value.some(target => target.row.session_id === id))
    }
    dialog.value = null
    freeTarget.value = null
    targets.value = []
    phrase.value = ''
    dialogReturn.value = false
    await refreshStorage()
  } catch (reason) {
    dialogError.value = `${message(reason)}${freed ? ` 已腾出 ${formatBytes(freed)}。` : ''}请刷新后查看状态，不会自动重发。`
  }
  finally { busy.value = false; progress.value = '' }
}
async function downloadResult() {
  error.value = ''
  try {
    const response = await ops.downloadActive(opsApi)
    const url = URL.createObjectURL(response.blob)
    const link = document.createElement('a')
    link.href = url; link.download = /filename="?([^";]+)"?/i.exec(response.contentDisposition ?? '')?.[1] ?? '阅卷系统备份.zip'
    link.click(); URL.revokeObjectURL(url)
  } catch (reason) { error.value = message(reason) }
}
watch(() => `${ops.activeJob?.id}:${ops.activeJob?.status}:${ops.activeJob?.updated_at}`, () => { void finalizeTerminalJob().catch(reason => { error.value = message(reason) }) })
async function initializeBackups() {
  await jobs.initialize()
  await Promise.all([ops.refreshBackups(opsApi), ops.recoverTrackedOperation(opsApi)])
}
onMounted(async () => {
  await Promise.all([initializeBackups(), refreshStorage()])
  await nextTick()
  if (position.value && storage.value && !controller.signal.aborted) {
    const workspace = document.getElementById('main-workspace')
    if (workspace && !workspace.scrollTop) workspace.scrollTop = position.value.top
  }
  await finalizeTerminalJob()
})
onBeforeUnmount(() => {
  controller.abort()
  if (storage.value) position.value = {
    top: document.getElementById('main-workspace')?.scrollTop ?? 0,
    table: originalsTable.value?.scrollTop ?? tableTop,
    ids: selected.value,
  }
})
</script>

<template>
  <section class="settings-data" aria-label="数据部分">
    <section class="settings-panel settings-maintenance" aria-labelledby="settings-maintenance-title">
      <header class="settings-panel__heading">
        <h2 id="settings-maintenance-title">数据与备份</h2>
        <div v-if="outcome || error || (notice && !dialog)" class="app-notice-group">
          <div v-if="outcome" class="settings-outcome app-notice" role="status"><span>{{ outcome }}</span><AppButton v-if="ops.operationState && ['prepared', 'restart_required'].includes(ops.operationState.status)" variant="secondary" :disabled="ops.operationLoading" @click="ops.cancelCurrent(opsApi)">撤销</AppButton></div>
          <FeedbackBanner v-if="error" tone="error" :description="error" dismissible @dismiss="error = ''" />
          <FeedbackBanner v-if="notice && !dialog" tone="success" :description="notice" dismissible @dismiss="notice = ''" />
        </div>
        <AppIconButton label="刷新空间与备份" :icon="RefreshCw" size="small" :disabled="loading || busy || ops.backupsLoading" @click="filesChanged" />
      </header>
      <div class="settings-maintenance-layout">
        <div class="settings-space">
          <StatePanel v-if="loading && !storage" kind="loading" compact title="正在统计空间…" />
          <StatePanel v-else-if="storageError" kind="error" compact :title="storage ? '空间统计更新失败，当前显示上次结果' : '空间占用暂时无法读取'"
            :description="storageError" retry-label="重新加载" @retry="refreshStorage" />
          <StorageSpacePanel v-if="storage" :storage="storage" :busy="busy || loading" :backup-blocked="ops.hasBlockingOperation || ops.resultUnknown"
            @clean="openCleanup" @manage-backups="openRestorePicker" @go-originals="goOriginals" @clean-legacy="dialog = 'legacy'" @manage-ai="manageAi" />
        </div>
        <div class="settings-data-lines">
          <section class="settings-backup" aria-labelledby="settings-backup-title">
            <div class="settings-data-line">
              <span class="settings-data-icon"><Archive :size="19" /></span>
              <div class="settings-line-info">
                <h3 id="settings-backup-title">
                  {{ latest ? (backupDownloadAvailable && latest.filename === ops.activeJob?.result.filename ? '备份完成' : '最近备份') : ops.backupsLoading || ops.backupsError ? '数据备份' : '暂无数据备份' }}
                  <AppHelpTooltip label="哪些旧备份会保留">
                    <p>手动与自动备份默认共留最新 1 份</p>
                    <ul>
                      <li>新备份成功后才清理旧备份。</li>
                      <li>待执行操作、原图恢复、其他备份或数据库仍需使用的文件继续保留。</li>
                      <li>数据库压缩快照按库各留最新 1 份。</li>
                    </ul>
                  </AppHelpTooltip>
                </h3>
                <span v-if="ops.backupsLoading && !latest" role="status" class="settings-note">正在读取备份清单…</span>
                <span v-else-if="latest" class="settings-note">{{ time(latest.created_at) }} · {{ formatBytes(latest.size_bytes) }}</span>
                <span v-else-if="!ops.backupsError" class="settings-note">尚未找到可恢复的压缩包</span>
              </div>
              <div class="settings-backup-actions">
                <AppButton variant="ghost" size="small" :disabled="busy || ops.hasBlockingOperation || ops.resultUnknown" title="备份管理与恢复" @click="openRestorePicker">备份管理</AppButton>
                <AppButton v-if="backupDownloadAvailable" variant="secondary" size="small" @click="downloadResult">下载</AppButton>
                <AppButton variant="secondary" size="small" :disabled="ops.hasBlockingOperation || busy || ops.resultUnknown" @click="backup()">立即备份</AppButton>
              </div>
            </div>
            <div class="app-notice-group">
              <StatePanel v-if="ops.backupsError" kind="error" compact title="备份清单暂时无法更新" retry-label="刷新清单" @retry="ops.refreshBackups(opsApi)" />
              <div v-if="backupRunning && !unknownResultInDialog" class="settings-inline" role="status">
                <progress class="settings-progress" :value="ops.preflightLoading || ops.submitting ? undefined : ops.activeJob?.progress ?? undefined" max="1" />
                <span class="settings-note">{{ backupProgress }}</span>
              </div>
              <FeedbackBanner v-if="ops.resultUnknown && !unknownResultInDialog" v-bind="unknownResultNotice" @action="refreshBackupStatus" />
              <p v-if="backupSucceeded && !backupDownloadAvailable" class="settings-note">该次备份文件当前不可用，现存备份可在备份管理中查看。</p>
              <FeedbackBanner v-if="ops.activeJob?.status === 'failed'" action-label="刷新状态" @action="refreshBackupStatus" role="alert" tone="error"
                :description="ops.activeJob.job_type.endsWith('_prepare') ? '恢复准备失败，业务数据尚未应用，请刷新备份清单后重新预检。' : '备份失败，没有生成可下载结果，请刷新状态后重试。'" />
              <FeedbackBanner v-if="ops.actionError && !ops.resultUnknown" role="alert" tone="error">{{ ops.actionError.message }}　{{ ops.actionError.impact }}</FeedbackBanner>
            </div>
          </section>
          <div class="settings-data-line">
            <span class="settings-data-icon"><FileStack :size="19" /></span>
            <div class="settings-line-info">
              <h3>学生原卷</h3>
              <span class="settings-note">{{ storage ? storage.sessions.length + ' 场考试 · ' + formatBytes(originalsBytes) : loading ? '正在统计…' : '暂时无法统计' }}</span>
            </div>
            <AppButton variant="ghost" size="small" :disabled="!storage || busy" @click="goOriginals">按考试管理<ChevronRight :size="14" /></AppButton>
          </div>
        </div>
      </div>
    </section>
    <AppDialog :open="originalsOpen || dialog !== null" :title="dialog ? dialogTitle : '按考试管理学生原卷'"
      class="settings-ops-dialog" :class="{ 'settings-exam-dialog': originalsOpen && !dialog }"
      :width="!dialog || dialog === 'restore-pick' || dialog === 'clear' ? 'wide' : 'default'" :dismissible="!dialogLocked"
      @open-auto-focus="focusCancel" @close-auto-focus="restoreOpener" @update:open="closeDialog">
      <section v-if="storage && originalsOpen" v-show="!dialog" ref="originalsHeading" tabindex="-1" class="settings-data settings-originals">
        <p v-if="examBytes !== originalsBytes" class="settings-note">
          表内扫描 PDF 和答卷图片合计 {{ formatBytes(examBytes) }}。原卷总占用 {{ formatBytes(originalsBytes) }} 还统计考试目录中的其他文件和整班样卷源文件。
        </p>
        <header class="settings-panel__heading settings-originals-heading" :class="{ 'has-selection': selectedRows.length > 0 || previousSelection !== null }">
          <FeedbackBanner v-if="originalsError" tone="error" :description="originalsError" action-label="刷新状态" @action="refreshOriginals" />
          <FeedbackBanner v-if="originalsNotice" tone="success" :description="originalsNotice" dismissible @dismiss="originalsNotice = ''" />
          <p v-if="progress && !dialog" class="settings-checking" role="status">{{ progress }}</p>
          <div class="settings-originals-toolbar">
            <span class="settings-selection-summary" role="status" aria-atomic="true">{{ selectedEstimate }}</span>
            <div class="settings-selection-actions" :style="{ visibility: selectedRows.length || previousSelection ? 'visible' : 'hidden' }">
              <AppButton v-if="previousSelection" variant="ghost" size="small" :disabled="busy" @click="undoSelection">撤销勾选更改</AppButton>
              <AppButton v-else variant="ghost" size="small" :disabled="busy" @click="toggleAll(false)">取消选择</AppButton>
              <AppButton variant="secondary" :disabled="!canReleaseBatch || busy" @click="beginCleanup('release', selectedRows)">删除扫描 PDF</AppButton>
              <AppButton variant="danger" class="settings-danger-outline" :disabled="!canClearBatch || busy" @click="beginCleanup('clear', selectedRows)">删除答卷图片</AppButton>
            </div>
          </div>
        </header>
        <div v-if="storage.sessions.length" ref="originalsTable" class="settings-table-scroll"><table class="app-table app-table--sticky settings-originals-table">
          <thead><tr><th><TCheckbox aria-label="全选可清理的考试" :checked="selectableRows.length > 0 && selected.length === selectableRows.length" :indeterminate="selected.length > 0 && selected.length < selectableRows.length" :disabled="busy || selectableRows.length === 0" @change="checked => toggleAll(checked)" /></th><th>考试</th><th class="is-num">扫描 PDF</th><th class="is-num">答卷图片</th><th class="is-num">合计</th><th>现在保存</th><th>操作</th></tr></thead>
          <tbody><tr v-for="row in storage?.sessions" :key="row.session_id" :class="{ 'is-selected': selected.includes(row.session_id) }">
            <td><TCheckbox :checked="selected.includes(row.session_id)" @change="checked => toggleRow(row.session_id, checked)" :value="row.session_id" :aria-label="`选择 ${row.name}`" :disabled="busy || !(row.can_release_scans || row.can_clear)" /></td>
            <td><strong>{{ row.name }}</strong><small>{{ time(row.created_at).slice(0, 10) }} · {{ row.status_label }}</small></td>
            <td class="settings-num is-num">{{ row.scan_bytes ? formatBytes(row.scan_bytes) : '—' }}</td>
            <td class="settings-num is-num">{{ row.page_bytes ? formatBytes(row.page_bytes) : '—' }}</td>
            <td class="settings-num is-num">{{ row.scan_bytes + row.page_bytes ? formatBytes(row.scan_bytes + row.page_bytes) : '—' }}</td>
            <td><span class="settings-inline">{{ savedContent(row).text }}<AppHelpTooltip v-if="savedContent(row).tip" label="已保存的内容"><p>{{ savedContent(row).tip }}</p></AppHelpTooltip></span></td>
            <td><div class="settings-row-actions"><AppButton v-if="row.originals_state === 'clearing'" variant="secondary" :disabled="!row.can_clear || busy" @click="beginCleanup('clear', [row])">继续清除</AppButton><AppButton v-else-if="row.originals_state !== 'cleared'" variant="secondary" :disabled="busy" @click="beginFree(row)">腾出空间</AppButton></div><small v-if="row.blocked_reason">{{ row.blocked_reason }}</small></td>
          </tr></tbody>
        </table></div>
        <StatePanel v-if="storage && !storage.sessions.length" kind="empty" compact title="还没有考试原卷" />
      </section>
        <template v-if="dialog === 'free'">
          <p v-if="!freeTarget" class="settings-note">正在读取状态…</p>
          <template v-else>
            <p class="settings-note">现在保存：{{ savedContent(freeTarget.snapshot).text }}</p>
            <FeedbackBanner v-if="freeTarget.snapshot.blocked_reason" tone="warning" :description="`暂时不能清理：${freeTarget.snapshot.blocked_reason}`" />
            <StatePanel v-if="!freeOptions.scans && !freeOptions.clear" kind="empty" compact title="原卷已经清理，分数和报告保留" />
            <div class="settings-free-options">
              <section v-if="freeOptions.scans" class="settings-free-card">
                <p class="settings-free-card__head"><strong>删除扫描 PDF</strong><span>可腾出 {{ formatBytes(freeTarget.snapshot.release_bytes) }}</span></p>
                <p class="settings-note">扫描 PDF 已拆成每人答卷图片，只在重新扫描归卷时使用。删除后查看原卷、AI 批改不受影响，但不能再重新扫描归卷。复核完成 7 天后系统也会自动删除。</p>
                <AppButton variant="secondary" :disabled="!freeTarget.snapshot.can_release_scans || busy" data-free-action="release" @click="enterSubView('release')">删除扫描 PDF</AppButton>
              </section>
              <section v-if="freeOptions.clear" class="settings-free-card">
                <p class="settings-free-card__head"><strong>删除答卷图片</strong><span>可腾出 {{ formatBytes(freeTarget.snapshot.clear_bytes) }}</span></p>
                <p class="settings-note">分数、每题得分、作答识别、报告、掌握度和老师改分都保留；之后不能查看原卷、不能 AI 重新批改、不能导出批注原卷。不可恢复。</p>
                <AppButton variant="danger" class="settings-danger-outline" :disabled="!freeTarget.snapshot.can_clear || busy" data-free-action="clear" @click="enterSubView('clear')">删除答卷图片…</AppButton>
              </section>
            </div>
          </template>
        </template>
        <p v-if="dialog === 'legacy'">这些标注图片已不再使用，清理不影响分数与原卷。</p>
        <ul v-if="dialog === 'release' && targets.length > 1" class="settings-cleanup-list">
          <li v-for="target in targets" :key="target.row.session_id">{{ target.row.name }} · {{ formatBytes(target.snapshot.release_bytes) }}</li>
        </ul>
        <p v-if="dialog === 'release'">可腾出 {{ formatBytes(freedEstimate) }}。查看原卷、AI 批改不受影响；之后不能再重新扫描归卷。</p>
        <template v-if="dialog === 'clear'">
          <div class="settings-keep-columns"><div><strong>会保留</strong><ul><li v-for="item in ['分数和排名', '每题得分与扣分原因', '识别出的作答内容', '成绩报告', '掌握度和训练记录', '老师改分']" :key="item">{{ item }}</li></ul></div><div><strong>之后无法</strong><ul><li v-for="item in ['查看原卷（含批改标记）', 'AI 重新批改', '重新扫描归卷', '导出批注原卷', '个人报告里的作答截图']" :key="item">{{ item }}</li></ul></div></div>
          <p>可腾出 {{ formatBytes(freedEstimate) }}。<strong>删除后不可恢复。</strong></p>
          <div v-if="uncoveredCount" class="settings-inline">
            <span class="settings-note">{{ targets.length > 1 ? `${uncoveredCount} 场考试尚未确认有原卷备份。` : '' }}备份后会重新核对原卷状态。</span>
            <AppButton variant="secondary" :disabled="ops.hasBlockingOperation || dialogLocked || ops.resultUnknown" @click="backup()">先备份</AppButton>
          </div>
          <div v-for="target in targets" :key="target.row.session_id" class="settings-backup-hint app-notice" :class="{ 'is-covered': target.snapshot.backup_covers_originals }">
            <span>{{ targets.length > 1 ? `${target.row.name} · ` : '' }}{{ target.snapshot.latest_backup_at ? `最近一次备份：${time(target.snapshot.latest_backup_at)}，${target.snapshot.backup_covers_originals ? '包含这场考试的原卷。' : '早于这场考试的批改或扫描 PDF 删除，不能确认备份里包含这些原卷。'}` : '尚无可用备份，建议先备份。' }}</span>
          </div>
        </template>
        <template v-if="dialog === 'restore-pick'">
          <FeedbackBanner v-if="notice" tone="success" :description="notice" dismissible @dismiss="notice = ''" />
          <StatePanel v-if="ops.backupsLoading && !ops.backups.length" kind="loading" compact title="正在读取备份清单…" />
          <StatePanel v-else-if="ops.backupsError" kind="error" compact :title="ops.backupsError.message" :description="ops.backups.length ? '显示上次清单，刷新后可操作。' : undefined" retry-label="刷新清单" @retry="refreshBackupList" />
          <StatePanel v-else-if="!ops.backups.length" kind="empty" compact title="还没有备份" description="可在下方创建完整备份。" />
          <div v-if="ops.backups.length" ref="restoreList" class="settings-restore-list">
            <table class="app-table app-table--sticky settings-backups-table">
              <thead><tr><th>时间</th><th>原因</th><th class="is-num">大小</th><th>操作</th></tr></thead>
              <tbody>
                <tr v-for="item in ops.backups" :key="item.filename">
                  <td>{{ time(item.created_at) }}</td>
                  <td>{{ reasons[item.reason] ?? '未记录' }}</td>
                  <td class="is-num">{{ formatBytes(item.size_bytes) }}</td>
                  <td>
                    <div class="settings-row-actions">
                      <AppButton v-if="item.kind === 'zip'" variant="secondary" size="small" :disabled="pickingBlocked"
                        :data-backup-action="'restore-' + item.filename" @click="beginRestore(item)">恢复…</AppButton>
                      <AppIconButton variant="secondary" size="small" :icon="Trash2" :label="'删除 ' + time(item.created_at) + ' 的备份'"
                        :disabled="pickingBlocked" :data-backup-action="'delete-' + item.filename" @click="beginDeleteBackup(item)" />
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="settings-note">完整备份不依赖旧备份，需要几分钟，期间临时多占一份备份空间。完成后会自动清理旧备份。</p>
          <div class="settings-inline">
            <AppButton variant="secondary" :disabled="ops.hasBlockingOperation || ops.resultUnknown || busy" @click="backup(true)">重新做一份完整备份</AppButton>
            <AppButton v-if="!ops.backupsError" ref="refreshListButton" variant="secondary" :disabled="dialogLocked" :loading="ops.backupsLoading" loading-label="正在刷新清单" @click="refreshBackupList">刷新清单</AppButton>
          </div>
          <FeedbackBanner v-if="ops.actionError && !ops.resultUnknown" tone="error">{{ ops.actionError.message }}。{{ ops.actionError.impact }}</FeedbackBanner>
        </template>
        <p v-if="backupRunning && unknownResultInDialog" role="status" class="settings-inline"><progress class="settings-progress" />{{ backupProgress }}</p>
        <FeedbackBanner v-if="unknownResultInDialog && ops.activeJob?.status === 'failed'" tone="error" :description="ops.activeJob.job_type.endsWith('_prepare') ? '恢复准备失败，请刷新状态并重新预检。' : '备份任务失败。请刷新状态，核对备份清单。'" action-label="刷新状态" @action="refreshBackupStatus" />
        <template v-if="dialog === 'restore'">
          <p v-if="restoringBackup"><strong>{{ time(restoringBackup.created_at) }}</strong> · {{ reasons[restoringBackup.reason] ?? '未记录' }} · {{ formatBytes(restoringBackup.size_bytes) }}</p>
          <p>用这份备份覆盖当前同名数据。重启应用后才生效，重启前可以撤销。</p><p class="settings-note">{{ ops.preflight?.summary.file_count ?? '—' }} 个文件 · {{ formatBytes(ops.preflight?.summary.total_expanded_bytes ?? ops.preflight?.summary.total_size_bytes ?? 0) }}</p></template>
        <template v-if="dialog === 'backup-delete' && backupToDelete"><p>删除 {{ time(backupToDelete.created_at) }} 的{{ backupReasonText(backupToDelete.reason) }}备份（{{ formatBytes(backupToDelete.size_bytes) }}）。删除后不能再用它恢复，其他备份和当前数据不受影响。</p></template>
        <FeedbackBanner v-if="ops.resultUnknown && unknownResultInDialog"
          v-bind="unknownResultNotice" @action="refreshBackupStatus" />
        <label v-if="dialog === 'clear' || dialog === 'restore'" class="settings-confirm-line"><span>输入「{{ dialog === 'clear' ? '确认清除' : '确认恢复' }}」继续</span><input v-model="phrase" class="app-input" data-testid="confirmation-phrase" autocomplete="off" :aria-label="dialog === 'clear' ? '输入确认清除' : '输入确认恢复'" :disabled="dialogLocked" @keydown.enter="confirmWithEnter"></label>
        <p v-if="dialog && (busy || checking)" class="settings-inline" role="status"><progress class="settings-progress" />{{ progress || (checking ? '正在刷新状态…' : dialog === 'backup-delete' ? '正在删除备份…' : '正在清理…') }}</p>
        <div class="app-notice-group">
          <FeedbackBanner v-if="dialog && dialogError" tone="error" :description="dialogError" action-label="刷新状态" @action="refreshCleanup" />
          <FeedbackBanner v-if="ops.actionError && !ops.resultUnknown && dialog === 'clear'" role="alert" tone="error" :description="ops.actionError.message" />
        </div>
        <template v-if="dialog" #footer>
          <AppButton v-if="dialogReturn && (dialog === 'release' || dialog === 'clear')" variant="secondary" :disabled="dialogLocked" @click="backToFree">返回</AppButton>
          <AppButton v-if="dialog === 'restore'" variant="secondary" :disabled="dialogLocked" @click="backToRestorePick">返回列表</AppButton>
          <AppButton ref="cancelButton" variant="secondary" :disabled="dialogLocked" @click="cancelDialog">{{ originalsOpen && dialog === 'free' ? '返回列表' : dialog === 'restore-pick' ? '关闭' : '取消' }}</AppButton>
          <AppButton v-if="dialog === 'release' || dialog === 'clear' || dialog === 'legacy' || dialog === 'restore' || dialog === 'backup-delete'"
            variant="danger" data-testid="confirm-operation" :disabled="!canSubmitDialog" :loading="busy || ops.submitting" @click="submitDialog">
            {{ dialog === 'release' ? '删除扫描 PDF' : dialog === 'clear' ? '删除答卷图片' : dialog === 'legacy' ? '清理' : dialog === 'backup-delete' ? '删除' : '恢复' }}
          </AppButton>
        </template>
    </AppDialog>
    <StorageCleanupDialog v-if="cleanupCategory" :key="cleanupCategory.key" :category="cleanupCategory.key" :label="cleanupCategory.label" @close="cleanupCategory = null" @done="cleanupDone" />
  </section>
</template>
