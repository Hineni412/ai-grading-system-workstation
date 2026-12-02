<script setup lang="ts">
import { preferredScrollBehavior } from '../../lib/utils'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Trash2 } from '@lucide/vue'
import AppDialog from '../design-system/AppDialog.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StorageSpacePanel from './StorageSpacePanel.vue'
import StorageCleanupDialog from './StorageCleanupDialog.vue'
import { Button } from '../ui/button'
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
const notice = ref('')
const selected = ref<number[]>([])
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
function goOriginals() {
  originalsHeading.value?.scrollIntoView({ behavior: preferredScrollBehavior(), block: 'start' })
  originalsHeading.value?.focus({ preventScroll: true })
}
async function manageAi() {
  await nextTick()
  const heading = document.getElementById('model-accounts-title')
  heading?.setAttribute('tabindex', '-1')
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
const freedEstimate = computed(() => targets.value.reduce((sum, t) => sum + (dialog.value === 'release' ? t.snapshot.release_bytes : t.snapshot.clear_bytes), 0))
const canSubmitDialog = computed(() => !busy.value && !ops.submitting && !dialogError.value
  && (dialog.value !== 'clear' || phrase.value === '确认清除')
  && (dialog.value !== 'restore' || phrase.value === '确认恢复'))
function time(value: string | null | undefined) { return value ? value.replace('T', ' ').replace(/\.\d+.*$/, '').slice(0, 16) : '暂无' }
function message(reason: unknown) { return reason instanceof ApiError ? reason.message : reason instanceof Error ? reason.message : '操作暂时无法完成' }
function savedContent(row: StorageSession): { text: string; tip: string | null } {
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
  loading.value = true
  try {
    const value = await storageApi.getStorage(controller.signal)
    if (controller.signal.aborted) return
    storage.value = value
    selected.value = selected.value.filter(id => value.sessions.some(row => row.session_id === id && (row.can_clear || row.can_release_scans)))
    error.value = ''
  } catch (reason) { if (!controller.signal.aborted) error.value = message(reason) }
  finally { loading.value = false }
}
function toggleAll(checked: boolean) { selected.value = checked ? selectableRows.value.map(row => row.session_id) : [] }
function closeDialog(value = false) {
  if (!value && !busy.value && !ops.submitting) {
    dialog.value = null; phrase.value = ''; dialogError.value = ''
    freeTarget.value = null; dialogReturn.value = false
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
  busy.value = true; dialogError.value = ''; error.value = ''; phrase.value = ''
  try {
    freeTarget.value = { row, snapshot: await storageApi.getOriginals(row.session_id) }
    dialogReturn.value = false
    dialog.value = 'free'
  } catch (reason) { error.value = message(reason) }
  finally { busy.value = false }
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
  busy.value = true; dialogError.value = ''; error.value = ''; phrase.value = ''; targets.value = []
  try {
    const fetched: Array<{ row: StorageSession; snapshot: SessionOriginals }> = []
    for (const row of rows) fetched.push({ row, snapshot: await storageApi.getOriginals(row.session_id) })
    const blocked = fetched.filter(t => !(mode === 'release' ? t.snapshot.can_release_scans : t.snapshot.can_clear))
    if (blocked.length) {
      error.value = blocked.map(t => `${t.row.name}：${t.snapshot.blocked_reason || '当前不能执行这项清理。'}`).join('；')
      return
    }
    targets.value = fetched
    dialog.value = mode
  } catch (reason) { error.value = message(reason) }
  finally { busy.value = false }
}
async function refreshCleanup() {
  if (busy.value) return
  await refreshStorage()
  if (dialog.value === 'release' || dialog.value === 'clear') await beginCleanup(dialog.value, targets.value.map(t => t.row))
  if (dialog.value === 'free' && freeTarget.value) {
    try { freeTarget.value = { ...freeTarget.value, snapshot: await storageApi.getOriginals(freeTarget.value.row.session_id) }; dialogError.value = '' }
    catch (reason) { dialogError.value = message(reason) }
  }
}
async function finalizeTerminalJob() {
  const job = ops.activeJob
  if (!job || !TERMINAL_JOB_STATUSES.has(job.status)) return
  const version = `${job.id}:${job.status}:${job.updated_at}`
  if (version === finalizedJobVersion) return
  finalizedJobVersion = version
  if (job.status === 'succeeded' && job.job_type.endsWith('_prepare')) await ops.recoverTrackedOperation(opsApi)
  if (job.status === 'succeeded' && job.job_type === 'ops_backup') {
    await ops.refreshBackups(opsApi)
    await refreshStorage()
    for (const target of targets.value) target.snapshot = await storageApi.getOriginals(target.row.session_id)
  }
}
async function backup(full = false) {
  if (ops.hasBlockingOperation || busy.value) return
  await ops.startPreflight({ operation: 'backup', reason: 'manual', scopes: ['grading'], full }, opsApi)
  if (ops.preflight?.operation === 'backup') await ops.submitConfirmed(opsApi)
  await finalizeTerminalJob()
}
async function refreshBackupStatus() {
  await jobs.initialize()
  await ops.initialize(opsApi)
}
function openRestorePicker() {
  phrase.value = ''; dialogError.value = ''
  dialog.value = 'restore-pick'
}
function backToRestorePick() {
  ops.resetFlow()
  dialog.value = 'restore-pick'
}
function backupReasonText(reason: string): string {
  return (reasons[reason] ?? '未记录').replace(/备份$/, '')
}
function beginDeleteBackup(item: OpsBackupItem) {
  backupToDelete.value = item
  dialogError.value = ''
  dialog.value = 'backup-delete'
}
async function confirmDeleteBackup() {
  const item = backupToDelete.value
  if (!item || busy.value || ops.submitting) return
  busy.value = true; dialogError.value = ''
  try {
    const result = await opsApi.deleteBackup(item.filename)
    backupToDelete.value = null
    notice.value = `已删除备份，腾出 ${formatBytes(result.freed_bytes)}。`
    await ops.refreshBackups(opsApi)
    const active = ops.activeJob
    if (active?.job_type === 'ops_backup' && active.result.filename === item.filename) await jobs.refresh(active.id)
    await refreshStorage()
    dialog.value = 'restore-pick'
  } catch (reason) { dialogError.value = message(reason) }
  finally { busy.value = false }
}
async function beginRestore(item: OpsBackupItem) {
  phrase.value = ''; dialogError.value = ''
  await ops.startPreflight({ operation: 'restore', backup_filename: item.filename }, opsApi)
  if (ops.preflight?.operation === 'restore') dialog.value = 'restore'
}
async function submitDialog() {
  if (busy.value || ops.submitting || (dialog.value === 'clear' && phrase.value !== '确认清除') || (dialog.value === 'restore' && phrase.value !== '确认恢复')) return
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
          if (result.kept_unrendered) notice.value += `有 ${result.kept_unrendered} 个文件还没拆成页面，已保留。`
        } catch (reason) { throw new Error(`${target.row.name}：${message(reason)}`) }
      }
    }
    notice.value = `已腾出 ${formatBytes(freed)}。${notice.value}`
    dialog.value = null; selected.value = []; freeTarget.value = null; dialogReturn.value = false
    await refreshStorage()
  } catch (reason) { dialogError.value = `${message(reason)}${freed ? ` 已腾出 ${formatBytes(freed)}。` : ''}请刷新后查看状态；不会自动重发。` }
  finally { busy.value = false; progress.value = '' }
}
async function downloadResult() {
  try {
    const response = await ops.downloadActive(opsApi)
    const url = URL.createObjectURL(response.blob)
    const link = document.createElement('a')
    link.href = url; link.download = /filename="?([^";]+)"?/i.exec(response.contentDisposition ?? '')?.[1] ?? '阅卷系统备份.zip'
    link.click(); URL.revokeObjectURL(url)
  } catch (reason) { error.value = message(reason) }
}
watch(() => `${ops.activeJob?.id}:${ops.activeJob?.status}:${ops.activeJob?.updated_at}`, () => { void finalizeTerminalJob().catch(reason => { error.value = message(reason) }) })
onMounted(async () => { await Promise.all([refreshStorage(), (async () => { await jobs.initialize(); await Promise.all([ops.refreshBackups(opsApi), ops.recoverTrackedOperation(opsApi)]) })()]); await finalizeTerminalJob() })
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <section class="settings-data" aria-label="数据部分">
    <div v-if="outcome || error || notice" class="settings-data-feedback">
      <div v-if="outcome" class="settings-outcome app-notice" role="status"><span>{{ outcome }}</span><AppButton v-if="ops.operationState && ['prepared', 'restart_required'].includes(ops.operationState.status)" variant="secondary" :disabled="ops.operationLoading" @click="ops.cancelCurrent(opsApi)">撤销</AppButton></div>
      <FeedbackBanner v-if="error" role="alert" tone="error" :description="error"><AppButton variant="secondary" size="small" :disabled="loading" @click="refreshStorage">刷新</AppButton></FeedbackBanner>
      <FeedbackBanner v-if="notice" role="status" tone="success" :description="notice" />
    </div>
    <section class="settings-panel settings-maintenance" aria-labelledby="settings-maintenance-title">
      <header class="settings-panel__heading">
        <h2 id="settings-maintenance-title">数据与备份</h2>
        <div v-if="storage" class="settings-data-total"><span>业务数据共</span><strong>{{ formatBytes(storage.total_bytes) }}</strong><AppHelpTooltip label="空间统计范围"><p>仅统计业务数据，不含程序和开发临时文件。</p></AppHelpTooltip></div>
      </header>
      <div class="settings-maintenance-layout">
        <p v-if="!storage" class="settings-note">{{ loading ? '正在统计空间…' : '空间占用暂时无法读取' }}</p>
        <StorageSpacePanel v-else :storage="storage" :busy="busy" @clean="openCleanup" @manage-backups="openRestorePicker" @go-originals="goOriginals" @clean-legacy="dialog = 'legacy'" @manage-ai="manageAi" />
        <section class="settings-backup" aria-labelledby="settings-backup-title">
          <h3 id="settings-backup-title">备份</h3>
          <div class="settings-backup-last">
            <span class="settings-note">{{ backupDownloadAvailable ? '备份完成' : '最近备份' }}</span>
            <div class="settings-backup-file"><span>{{ time(latest?.created_at) }}</span><span v-if="latest" class="settings-note settings-num">{{ formatBytes(latest.size_bytes) }}</span></div>
          </div>
          <div v-if="backupRunning" class="settings-inline"><progress class="settings-progress" :value="ops.activeJob?.progress ?? undefined" max="1" /><span class="settings-note">{{ ops.activeJob?.detail || '正在准备…' }}</span></div>
          <div class="settings-backup-actions">
            <AppButton variant="primary" :disabled="ops.hasBlockingOperation || busy || ops.resultUnknown" @click="backup()">立即备份</AppButton>
            <AppButton v-if="backupDownloadAvailable" variant="secondary" @click="downloadResult">下载</AppButton>
            <AppButton variant="ghost" class="settings-danger-ghost is-danger" :disabled="ops.hasBlockingOperation || ops.resultUnknown" @click="openRestorePicker">从备份恢复…</AppButton>
          </div>
          <FeedbackBanner v-if="ops.resultUnknown && !unknownResultInDialog"
            v-bind="unknownResultNotice" @action="refreshBackupStatus" />
          <p v-if="backupSucceeded && !backupDownloadAvailable" class="settings-note">该次备份文件当前不可用，现存备份可在备份管理中查看。</p>
          <div class="settings-backup-policy"><span class="settings-note">手动与自动备份默认共留最新 1 份</span><AppHelpTooltip label="备份保留规则"><p>手动与自动备份默认共留最新 1 份。新备份成功后清理旧备份；待执行操作、原图恢复、备份依赖或其他数据库仍需要的文件继续保留。专项数据库压缩快照按库各留最新 1 份。</p></AppHelpTooltip></div>
          <FeedbackBanner v-if="ops.activeJob?.status === 'failed'" role="alert" tone="error" :description="ops.activeJob.job_type.endsWith('_prepare') ? '恢复准备失败，业务数据尚未应用；请刷新备份清单后重新预检。' : '备份失败，没有生成可下载结果，请刷新状态后重试。'" />
          <FeedbackBanner v-if="ops.actionError && !ops.resultUnknown" role="alert" tone="error">{{ ops.actionError.message }}；{{ ops.actionError.impact }}</FeedbackBanner>
        </section>
      </div>
    </section>
    <section class="settings-panel settings-originals">
      <header class="settings-panel__heading settings-originals-heading" :class="{ 'has-selection': selectedRows.length > 0 }">
        <h2 ref="originalsHeading" tabindex="-1">学生原卷 · 按考试</h2>
        <div class="settings-originals-toolbar">
          <span class="settings-selection-summary" role="status" aria-live="polite" aria-atomic="true"><template v-if="selectedRows.length">已选 {{ selectedRows.length }} 场 · 可腾出 {{ formatBytes(selectedRows.reduce((sum, row) => sum + row.clear_bytes, 0)) }}</template><template v-else-if="clearableBytes > 0">最多可腾出 {{ formatBytes(clearableBytes) }}</template></span>
          <div class="settings-selection-actions" :style="{ visibility: selectedRows.length ? 'visible' : 'hidden' }">
            <AppButton variant="secondary" :disabled="!canReleaseBatch || busy" @click="beginCleanup('release', selectedRows)">删除扫描 PDF</AppButton>
            <AppButton variant="danger" class="settings-danger-outline" :disabled="!canClearBatch || busy" @click="beginCleanup('clear', selectedRows)">删除答卷图片</AppButton>
          </div>
        </div>
      </header>
      <div class="settings-table-scroll"><table class="app-table settings-originals-table">
        <thead><tr><th><TCheckbox aria-label="全选可清理的考试" :checked="selectableRows.length > 0 && selected.length === selectableRows.length" :disabled="busy || selectableRows.length === 0" @change="checked => toggleAll(checked)" /></th><th>考试</th><th class="is-num">占用</th><th>现在保存</th><th>操作</th></tr></thead>
        <tbody><tr v-for="row in storage?.sessions" :key="row.session_id" :class="{ 'is-selected': selected.includes(row.session_id) }">
          <td><TCheckbox :checked="selected.includes(row.session_id)" @change="checked => selected = checked ? [...selected, row.session_id] : selected.filter(value => value !== row.session_id)" :value="row.session_id" :aria-label="`选择 ${row.name}`" :disabled="busy || !(row.can_release_scans || row.can_clear)" /></td>
          <td><strong>{{ row.name }}</strong><small>{{ time(row.created_at).slice(0, 10) }} · {{ row.status_label }}</small></td>
          <td class="settings-num is-num">{{ row.scan_bytes + row.page_bytes ? formatBytes(row.scan_bytes + row.page_bytes) : '—' }}</td>
          <td><span class="settings-inline">{{ savedContent(row).text }}<AppHelpTooltip v-if="savedContent(row).tip" label="说明"><p>{{ savedContent(row).tip }}</p></AppHelpTooltip></span></td>
          <td><div class="settings-row-actions"><AppButton v-if="row.originals_state === 'clearing'" variant="secondary" :disabled="!row.can_clear || busy" @click="beginCleanup('clear', [row])">继续清除</AppButton><AppButton v-else-if="row.originals_state !== 'cleared'" variant="secondary" :disabled="busy" @click="beginFree(row)">腾出空间</AppButton></div><small v-if="row.blocked_reason">{{ row.blocked_reason }}</small></td>
        </tr></tbody>
      </table></div>
      <StatePanel v-if="storage && !storage.sessions.length" kind="empty" compact title="还没有考试原卷" />
    </section>
    <AppDialog :open="dialog !== null" :title="dialogTitle" class="settings-ops-dialog" :dismissible="!(busy || ops.submitting)" @update:open="closeDialog">
        <template v-if="dialog === 'free'">
          <p v-if="!freeTarget" class="settings-note">正在读取状态…</p>
          <template v-else>
            <p class="settings-note">现在保存：{{ savedContent(freeTarget.row).text }}</p>
            <FeedbackBanner v-if="freeTarget.snapshot.blocked_reason" tone="warning" :description="`暂时不能清理：${freeTarget.snapshot.blocked_reason}`" />
            <div class="settings-free-options">
              <section v-if="freeOptions.scans" class="settings-free-card">
                <p class="settings-free-card__head"><strong>删除扫描 PDF</strong><span>可腾出 {{ formatBytes(freeTarget.snapshot.release_bytes) }}</span></p>
                <p class="settings-note">扫描 PDF 已拆成每人答卷图片，只在重新扫描归卷时使用。删除后查看原卷、AI 批改不受影响，但不能再重新扫描归卷。复核完成 7 天后系统也会自动删除。</p>
                <AppButton variant="secondary" :disabled="!freeTarget.snapshot.can_release_scans || busy" @click="enterSubView('release')">删除扫描 PDF</AppButton>
              </section>
              <section v-if="freeOptions.clear" class="settings-free-card">
                <p class="settings-free-card__head"><strong>删除答卷图片</strong><span>可腾出 {{ formatBytes(freeTarget.snapshot.clear_bytes) }}</span></p>
                <p class="settings-note">分数、每题得分、作答识别、报告、掌握度和老师改分都保留；之后不能查看原卷、不能 AI 重新批改、不能导出批注原卷。不可恢复。</p>
                <AppButton variant="danger" class="settings-danger-outline" :disabled="!freeTarget.snapshot.can_clear || busy" @click="enterSubView('clear')">删除答卷图片…</AppButton>
              </section>
            </div>
          </template>
        </template>
        <p v-if="dialog === 'legacy'">这些标注图片已不再使用，清理不影响分数与原卷。</p>
        <p v-if="dialog === 'release'">可腾出 {{ formatBytes(freedEstimate) }}。查看原卷、AI 批改不受影响；之后不能再重新扫描归卷。</p>
        <template v-if="dialog === 'clear'">
          <div class="settings-keep-columns"><div><strong>会保留</strong><ul><li v-for="item in ['分数和排名', '每题得分与扣分原因', '识别出的作答内容', '成绩报告', '掌握度和训练记录', '老师改分']" :key="item">{{ item }}</li></ul></div><div><strong>之后无法</strong><ul><li v-for="item in ['查看原卷（含批改标记）', 'AI 重新批改', '重新扫描归卷', '导出批注原卷', '个人报告里的作答截图']" :key="item">{{ item }}</li></ul></div></div>
          <p>可腾出 {{ formatBytes(freedEstimate) }}</p>
          <div v-for="target in targets" :key="target.row.session_id" class="settings-backup-hint app-notice" :class="{ 'is-covered': target.snapshot.backup_covers_originals }">
            <span>{{ targets.length > 1 ? `${target.row.name} · ` : '' }}{{ target.snapshot.latest_backup_at ? `最近一次备份：${time(target.snapshot.latest_backup_at)}，${target.snapshot.backup_covers_originals ? '包含这场考试的原卷。' : '早于这场考试的批改或扫描 PDF 删除，不能确认备份里包含这些原卷。'}` : '尚无可用备份，建议先备份。' }}</span>
            <AppButton v-if="!target.snapshot.backup_covers_originals" variant="secondary" :disabled="ops.hasBlockingOperation || busy || ops.resultUnknown" @click="backup()">先备份</AppButton>
          </div>
        </template>
        <template v-if="dialog === 'restore-pick'">
          <p class="settings-note">备份用来恢复数据；不再需要的可以删除。</p>
          <div class="settings-restore-list"><table class="app-table settings-backups-table settings-backups-manage"><thead><tr><th>时间</th><th>原因</th><th class="is-num">大小</th><th>操作</th></tr></thead><tbody>
            <tr v-for="item in ops.backups" :key="item.filename"><td>{{ time(item.created_at) }}</td><td>{{ reasons[item.reason] ?? '未记录' }}</td><td class="is-num">{{ formatBytes(item.size_bytes) }}</td><td><div class="settings-row-actions"><AppButton v-if="item.kind === 'zip'" variant="secondary" size="small" :disabled="busy || ops.hasBlockingOperation || ops.submitting" @click="beginRestore(item)">恢复…</AppButton><Button variant="outline" size="icon-sm" type="button" title="删除这份备份" :aria-label="`删除 ${time(item.created_at)} 的备份`" :disabled="busy || ops.hasBlockingOperation || ops.submitting" @click="beginDeleteBackup(item)"><Trash2 :size="15" :stroke-width="1.8" aria-hidden="true" /></Button></div></td></tr>
          </tbody></table></div><p class="settings-note" style="margin-top:8px">重新做一份完整备份：生成一份不依赖旧备份的新备份，完成后旧备份会自动清理；需要几分钟，期间临时多占一份备份空间。</p><div class="settings-inline"><AppButton variant="secondary" :disabled="ops.hasBlockingOperation || ops.resultUnknown || busy" @click="backup(true)">重新做一份完整备份</AppButton></div>
          <FeedbackBanner v-if="ops.backupsError" role="alert" tone="error" :description="ops.backupsError.message"><AppButton variant="secondary" size="small" @click="ops.refreshBackups(opsApi)">刷新</AppButton></FeedbackBanner><StatePanel v-else-if="!ops.backups.length" kind="empty" compact title="当前没有备份" />
          <FeedbackBanner v-if="ops.actionError && !ops.resultUnknown" role="alert" tone="error">{{ ops.actionError.message }}；{{ ops.actionError.impact }}</FeedbackBanner>
        </template>
        <template v-if="dialog === 'restore'"><p>用这份备份覆盖当前同名数据。重启应用后才生效，重启前可以撤销。</p><p class="settings-note">{{ ops.preflight?.summary.file_count ?? '—' }} 个文件 · {{ formatBytes(ops.preflight?.summary.total_expanded_bytes ?? ops.preflight?.summary.total_size_bytes ?? 0) }}</p></template>
        <template v-if="dialog === 'backup-delete' && backupToDelete"><p>删除 {{ time(backupToDelete.created_at) }} 的{{ backupReasonText(backupToDelete.reason) }}备份（{{ formatBytes(backupToDelete.size_bytes) }}）。删除后不能再用它恢复，其他备份和当前数据不受影响。</p></template>
        <FeedbackBanner v-if="ops.resultUnknown && unknownResultInDialog"
          v-bind="unknownResultNotice" @action="refreshBackupStatus" />
        <label v-if="dialog === 'clear' || dialog === 'restore'" class="settings-confirm-line"><span>输入「{{ dialog === 'clear' ? '确认清除' : '确认恢复' }}」继续</span><input v-model="phrase" class="app-input" data-testid="confirmation-phrase" autocomplete="off" :aria-label="dialog === 'clear' ? '输入确认清除' : '输入确认恢复'" :disabled="busy || ops.submitting" @keydown.enter.prevent="canSubmitDialog && submitDialog()"></label>
        <p v-if="busy" class="settings-inline" role="status"><progress class="settings-progress" />{{ progress || '正在清理…' }}</p>
        <FeedbackBanner v-if="dialogError" role="alert" tone="error" :description="dialogError"><AppButton variant="secondary" size="small" :disabled="busy" @click="refreshCleanup">刷新</AppButton></FeedbackBanner>
        <FeedbackBanner v-if="ops.actionError && !ops.resultUnknown && dialog === 'clear'" role="alert" tone="error" :description="ops.actionError.message" />
        <template #footer><AppButton v-if="dialog === 'free'" variant="secondary" :disabled="busy" @click="closeDialog()">关闭</AppButton><template v-else><AppButton v-if="dialogReturn && (dialog === 'release' || dialog === 'clear')" variant="secondary" :disabled="busy" @click="backToFree">返回</AppButton><AppButton variant="secondary" :disabled="busy || ops.submitting" @click="cancelDialog">{{ dialog === 'restore-pick' ? '关闭' : '取消' }}</AppButton><AppButton v-if="dialog === 'restore'" variant="ghost" :disabled="busy || ops.submitting" @click="backToRestorePick">返回列表</AppButton><AppButton v-if="dialog === 'release' || dialog === 'clear' || dialog === 'legacy' || dialog === 'restore' || dialog === 'backup-delete'" :variant="dialog === 'clear' || dialog === 'restore' || dialog === 'backup-delete' ? 'danger' : 'primary'" data-testid="confirm-operation" :disabled="!canSubmitDialog" @click="submitDialog">{{ dialog === 'release' ? '删除扫描 PDF' : dialog === 'clear' ? '删除答卷图片' : dialog === 'legacy' ? '清理' : dialog === 'backup-delete' ? '删除' : '恢复' }}</AppButton></template></template>
    </AppDialog>
    <StorageCleanupDialog v-if="cleanupCategory" :key="cleanupCategory.key" :category="cleanupCategory.key" :label="cleanupCategory.label" @close="cleanupCategory = null" @done="cleanupDone" />
  </section>
</template>
