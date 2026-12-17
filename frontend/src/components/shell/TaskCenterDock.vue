<script setup lang="ts">
import AppIconButton from '../design-system/AppIconButton.vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Activity, BellOff, ChevronDown, CircleAlert, Clock3, GripVertical, History, RefreshCw, X } from '@lucide/vue'
import { assemblyBasketOpen, dockPanel } from '../../composables/workspace-dock'
import WorkspaceDock from './WorkspaceDock.vue'
import { useTaskGroups } from './useTaskGroups'
import { TERMINAL_JOB_STATUSES, type JobResponse } from '../../api/jobs'
import { exportsApi } from '../../api/exports'
import { useSessionSwitch } from '../../composables/useSessionSwitch'
import { useJobStore } from '../../stores/jobs'
import { useSessionStore } from '../../stores/session'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { needsAttention, taskDetail, taskName, taskOutcome, taskScope, taskSessionId, taskTarget } from './task-center-format'

const jobs = useJobStore()
const sessions = useSessionStore()
const { switchSession } = useSessionSwitch()
const route = useRoute()
const router = useRouter()
const open = computed(() => dockPanel.value === 'tasks')
const hidden = ref(false)
const refreshing = ref(false)
const { tab, tabs, expanded, pinnedId, undoIds, now, failedReads, displayed, completed, recent, active,
  featured, groups, mute, restore, stale } = useTaskGroups(open)
const cancelling = ref<number | null>(null)
const downloading = ref<number | null>(null)
const downloaded = ref(new Set<number>())
const downloadError = ref('')
const navigationError = ref<{ id: number; message: string } | null>(null)
const cards = ref<number[]>([])
const announcement = ref('')
let announcementTimer: ReturnType<typeof setTimeout> | undefined
const cardJobs = computed(() => cards.value.map(id => jobs.jobs[id]).filter((job): job is JobResponse => !!job && !jobs.references.get(job.id)?.dismissedAt))
watch(assemblyBasketOpen, show => {
  if (show) cards.value = cards.value.slice(-1)
})
const examNames = computed(() => new Map(sessions.sessions.map(session => [session.id, session.name])))
const paperLabels = ref<Record<number, string>>({})
const paperIds = ref<Record<number, number | undefined>>({})
const contextVersions = new Map<number, string>()
const contextRequests = new Map<number, { version: string; controller: AbortController; promise: Promise<void> }>()
const paperTaskTypes = new Set(['question_import', 'tagging_sync', 'question_bank_repair', 'criterion_backfill', 'knowledge_link', 'answer_draft', 'taxonomy_suggestion', 'chapter_type_organize', 'question_type_pool', 'question_type_pool_publish'])

function durationMs(job: JobResponse): number {
  const end = Date.parse(job.finished_at ?? '')
  return Math.max(0, (Number.isFinite(end) ? end : Date.now()) - Date.parse(job.started_at ?? job.created_at))
}
function elapsed(job: JobResponse): string {
  const duration = TERMINAL_JOB_STATUSES.has(job.status) ? durationMs(job)
    : (job.status === 'paused' ? Date.parse(job.updated_at) : now.value) - Date.parse(job.started_at ?? job.created_at)
  const seconds = Math.max(0, Math.floor(duration / 1000))
  return `已用时 ${Math.floor(seconds / 60)} 分 ${String(seconds % 60).padStart(2, '0')} 秒`
}
function startedAt(job: JobResponse): string {
  return new Date(job.started_at ?? job.created_at).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })
}
function scope(job: JobResponse): string {
  return taskScope(job, examNames.value, paperLabels.value[job.id] ?? (paperTaskTypes.has(job.job_type) ? '正在读取所属试卷…' : undefined))
}
function park() {
  hidden.value = true
  dockPanel.value = null
  clearTimeout(announcementTimer)
  announcement.value = '任务入口已隐藏，可从导航栏的“任务中心”找回'
  announcementTimer = setTimeout(showNextAnnouncement, 4000)
}
function markVisibleRead(): void {
  for (const job of completed.value) jobs.markRead(job.id)
}
function onSourcePage(job: JobResponse): boolean {
  const target = taskTarget(job)
  const sessionId = taskSessionId(job)
  return !!target && route.name === target.source
    && (sessionId === null || sessionId === sessions.selectedSessionId)
}
function hideCard(id: number, read = false): void {
  cards.value = cards.value.filter(value => value !== id)
  const job = jobs.jobs[id]
  if (read && job && !needsAttention(job)) jobs.markRead(id)
}

watch(() => jobs.completions.length, () => {
  for (const event of jobs.completions.splice(0)) {
    const job = jobs.jobs[event.id]
    if (!job || !event.live || jobs.references.get(job.id)?.dismissedAt) continue
    if (open.value || onSourcePage(job)) {
      if (!needsAttention(job)) jobs.markRead(job.id)
      continue
    }
    const sessionId = taskSessionId(job)
    if (sessionId !== null && sessionId !== sessions.selectedSessionId) continue
    if (job.status === 'cancelled' || durationMs(job) <= 5000) continue
    cards.value = assemblyBasketOpen.value ? [job.id] : [...cards.value.filter(id => id !== job.id), job.id].slice(-3)
  }
}, { immediate: true })

function showNextAnnouncement(): void {
  const id = jobs.announcements.shift()
  const job = id === undefined ? undefined : jobs.jobs[id]
  if (!job) { announcement.value = ''; announcementTimer = undefined; return }
  announcement.value = `已在后台开始：${taskName(job)}，可以去做别的事`
  announcementTimer = setTimeout(() => { announcement.value = ''; showNextAnnouncement() }, 3000)
}
watch(() => jobs.announcements.length, () => {
  if (announcementTimer === undefined) showNextAnnouncement()
}, { immediate: true })

async function loadContexts(force = false, list = displayed.value): Promise<void> {
  await Promise.all(list.filter(job => paperTaskTypes.has(job.job_type)).map(async job => {
    const version = `${job.status}:${JSON.stringify(job.payload.question_ids ?? [])}`
    const pending = contextRequests.get(job.id)
    if (pending?.version === version) return pending.promise
    if (!force && contextVersions.get(job.id) === version) return
    pending?.controller.abort()
    const controller = new AbortController()
    const promise = (async () => {
      try {
        const { questionBankApi } = await import('../../api/question-bank')
        const context = await questionBankApi.taskContext(job.id, controller.signal)
        if (controller.signal.aborted) return
        const titles = context.papers.slice(0, 2).map(paper => paper.title?.trim() || `试卷 ${paper.id}`)
        paperLabels.value[job.id] = titles.length
          ? `试卷：${titles.join('、')}${context.papers.length > 2 ? ` 等 ${context.papers.length} 份` : ''}`
          : context.source_filename ? `导入文件：${context.source_filename}` : '所属试卷未记录或已移除'
        paperIds.value[job.id] = context.papers.length === 1 ? context.papers[0]?.id : undefined
        contextVersions.set(job.id, version)
      } catch {
        if (!controller.signal.aborted) {
          paperLabels.value[job.id] = '所属试卷暂时无法读取'
          paperIds.value[job.id] = undefined
          contextVersions.delete(job.id)
        }
      } finally {
        if (contextRequests.get(job.id)?.controller === controller) contextRequests.delete(job.id)
      }
    })()
    contextRequests.set(job.id, { version, controller, promise })
    await promise
  }))
}
watch(() => open.value ? displayed.value.map(job => job.id + ':' + job.status).join(',') : '', () => {
  if (open.value && !refreshing.value) void loadContexts()
})
async function refresh(): Promise<void> {
  if (refreshing.value) return
  refreshing.value = true
  try {
    await jobs.refreshTracked(reference => !reference.dismissedAt, { refreshLoaded: true })
    if (open.value) {
      markVisibleRead()
      await loadContexts(true)
    }
  } finally { refreshing.value = false }
}
watch(open, value => {
  if (!value) return
  hidden.value = false
  navigationError.value = null
  cards.value = []
  markVisibleRead()
  void refresh()
})
async function viewJob(job: JobResponse): Promise<void> {
  navigationError.value = null
  if (paperTaskTypes.has(job.job_type)) await loadContexts(false, [job])
  const target = taskTarget(job, paperIds.value[job.id])
  if (!target) return
  try {
    if (target.sessionId !== null) {
      if (!await switchSession(target.sessionId, { destination: target.route })) {
        navigationError.value = { id: job.id, message: '未切换考试，请核对当前页面和考试列表后重试。' }
        return
      }
    } else {
      const failure = await router.push(target.route)
      if (failure && router.currentRoute.value.fullPath !== router.resolve(target.route).fullPath) return
    }
    jobs.markRead(job.id)
    hideCard(job.id)
    dockPanel.value = null
  } catch {
    navigationError.value = { id: job.id, message: '无法打开所属页面，请检查考试是否仍在列表中。' }
  }
}
async function cancel(id: number): Promise<void> {
  cancelling.value = id
  try { await jobs.cancel(id) } finally { cancelling.value = null }
}
async function downloadPersonalReport(id: number): Promise<void> {
  if (downloading.value !== null) return
  downloading.value = id
  downloadError.value = ''
  try {
    const file = await exportsApi.downloadJobFile(id)
    const url = URL.createObjectURL(file.blob)
    const link = document.createElement('a')
    link.href = url
    link.download = file.filename
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    downloaded.value = new Set([...downloaded.value, id])
  } catch { downloadError.value = '下载未完成，文件可能已经下载或过期。需要时可重新导出。' }
  finally { downloading.value = null }
}
onBeforeUnmount(() => {
  clearTimeout(announcementTimer)
  for (const request of contextRequests.values()) request.controller.abort()
})
</script>

<template>
  <WorkspaceDock :running="active.length" :attention="recent.length" :progress="featured?.progress ?? 0"
    :name="featured ? taskName(featured) : ''" :hidden="hidden">
    <template #actions>
      <button type="button" aria-label="刷新任务状态" title="刷新任务状态" :disabled="refreshing" @click="refresh">
        <RefreshCw :size="16" :class="{ 'is-refreshing': refreshing }" />
      </button>
    </template>
    <nav class="tc-tabs" aria-label="任务分类">
      <button v-for="option in tabs" :key="option.id" type="button" :aria-pressed="tab === option.id"
        @click="tab = option.id; undoIds = []">
        <History v-if="option.id === 'history'" :size="14" />{{ option.label }}
        <span v-if="option.count !== null">{{ option.count }}</span>
      </button>
    </nav>
    <div v-if="undoIds.length" class="tc-undo" role="status">
      已收起 {{ undoIds.length }} 条提醒，原任务保留
      <AppButton variant="ghost" size="small" @click="restore(undoIds)">撤销</AppButton>
    </div>
    <div :key="tab" class="tc-list">
      <StatePanel v-if="failedReads" kind="error" compact :title="failedReads + ' 项任务状态暂时无法读取'"
        :retry-label="refreshing ? undefined : '重新读取'" @retry="refresh" />
      <StatePanel v-else-if="!groups.some(group => group.items.length)" compact :kind="refreshing ? 'loading' : 'empty'"
        :title="refreshing ? '正在刷新…' : tab === 'current' ? '当前没有任务' : tab === 'muted' ? '没有收起的提醒' : '暂无历史记录'" />
      <p v-if="downloadError" class="is-error" role="alert">{{ downloadError }}</p>
      <template v-for="group in groups" :key="group.title">
        <section v-if="group.items.length" :aria-label="group.title">
          <div v-if="group.title === '较早提醒'" class="tc-older">
            <button type="button" :aria-expanded="expanded" @click="expanded = !expanded">
              <ChevronDown :size="15" />较早提醒 · {{ group.items.length }}
            </button>
            <AppButton variant="ghost" size="small" @click="mute(group.items)">全部收起</AppButton>
          </div>
          <h3 v-else-if="tab === 'current'">{{ group.title }} <span>{{ group.items.length }}</span></h3>
          <template v-if="expanded || group.title !== '较早提醒'">
            <article v-for="job in group.items" :key="job.id" class="tc-row" :data-job-id="job.id"
              :class="{ 'is-alert': tab === 'current' && group.title !== '进行中', 'has-error': taskOutcome(job).tone === 'error' }">
              <div class="task-center-line">
                <span class="tc-icon">
                  <CircleAlert v-if="group.title === '需要处理' || group.title === '较早提醒'" :size="17" />
                  <Activity v-else-if="group.title === '进行中'" :size="17" />
                  <Clock3 v-else :size="16" />
                </span>
                <strong>{{ taskName(job) }}</strong>
                <b v-if="group.title === '进行中'">{{ Math.round(job.progress * 100) }}%</b>
                <span v-else class="task-center-status">{{ stale(job) ? '进度待确认' : taskOutcome(job).label }}</span>
              </div>
              <p class="tc-scope">{{ scope(job) }}</p>
              <p v-if="stale(job)">状态已有 {{ Math.floor((now - Date.parse(job.updated_at)) / 60000) }} 分钟未更新，可刷新核对。</p>
              <p v-else-if="taskDetail(job) !== '正在处理。'">{{ taskDetail(job) }}</p>
              <progress v-if="group.title === '进行中'" :value="job.progress" max="1" :aria-label="taskName(job) + '进度'" />
              <p class="task-center-muted">
                <template v-if="group.title === '进行中'">{{ elapsed(job) }} · </template>
                {{ new Date(job.started_at ?? job.created_at).toLocaleDateString('zh-CN') }} {{ startedAt(job) }} 开始
              </p>
              <div class="tc-actions">
                <AppButton v-if="taskTarget(job)" variant="secondary" @click="viewJob(job)">去查看</AppButton>
                <AppButton v-if="job.job_type === 'personal_report_bundle' && job.status === 'succeeded' && typeof job.result.download_url === 'string' && !downloaded.has(job.id)"
                  variant="secondary" :disabled="downloading !== null" :loading="downloading === job.id"
                  loading-label="正在下载个人报告" @click="downloadPersonalReport(job.id)">下载个人报告</AppButton>
                <AppButton v-if="tab === 'muted'" variant="ghost" @click="restore([job.id])">恢复提醒</AppButton>
                <AppButton v-else-if="group.title === '进行中' && featured?.id !== job.id"
                  variant="ghost" @click="pinnedId = job.id">浮窗显示</AppButton>
                <AppButton v-else-if="tab === 'current' && group.title !== '进行中'" variant="ghost"
                  title="仅收起提醒，原任务保留" @click="mute([job])">收起提醒</AppButton>
                <AppButton v-if="!TERMINAL_JOB_STATUSES.has(job.status)" class="is-danger" variant="ghost"
                  :disabled="job.cancel_requested || cancelling !== null" :loading="cancelling === job.id"
                  loading-label="正在请求取消" @click="cancel(job.id)">{{ job.cancel_requested ? '已请求取消' : '取消任务' }}</AppButton>
              </div>
              <p v-if="navigationError?.id === job.id" class="is-error" role="alert">{{ navigationError.message }}</p>
              <div v-if="jobs.syncErrors[job.id] || stale(job)" class="task-center-line is-error" role="alert">
                <span>{{ jobs.syncErrors[job.id]?.message }}</span>
                <AppButton variant="ghost" :disabled="refreshing" @click="refresh">刷新状态</AppButton>
              </div>
            </article>
          </template>
        </section>
      </template>
    </div>
    <footer class="tc-foot">
      <BellOff v-if="tab === 'muted'" :size="14" /><History v-else :size="14" />
      <span>{{ tab === 'current' ? '完成后自动移入历史记录' : tab === 'muted' ? '恢复提醒后回到当前列表' : '保留最近 20 条完成记录' }}</span>
      <button type="button" @click="park">隐藏任务入口</button>
    </footer>
    <template #cards>
      <article v-for="job in cardJobs" :key="job.id" class="task-center-card" :data-job-id="job.id" :class="`is-${taskOutcome(job).tone}`">
        <div class="task-center-line">
          <GripVertical v-if="!assemblyBasketOpen" :size="16" /><strong>{{ taskName(job) }}</strong>
          <span class="task-center-status" :class="`is-${taskOutcome(job).tone}`">{{ taskOutcome(job).label }}</span>
          <AppIconButton size="compact" type="button" class="task-center-card__close" :label="`关闭${taskName(job)}结果提醒`" @click="hideCard(job.id, true)"><X :size="16" aria-hidden="true" /></AppIconButton>
        </div>
        <p v-if="!assemblyBasketOpen">{{ taskOutcome(job).note || taskDetail(job) }}</p>
        <div v-if="!assemblyBasketOpen" class="task-center-line">
          <span class="task-center-muted">{{ elapsed(job) }}</span>
          <AppButton v-if="taskTarget(job)" variant="secondary" @click="viewJob(job)">去查看</AppButton>
        </div>
        <p v-if="navigationError?.id === job.id" class="is-error" role="alert">{{ navigationError.message }}</p>
        <div class="task-center-card__countdown" aria-hidden="true"><i @animationend="hideCard(job.id)" /></div>
      </article>
    </template>
    <template #announcement>
      <div class="task-center-announcement" role="status" aria-live="polite" aria-atomic="true">
        <span v-if="announcement">{{ announcement }}</span>
      </div>
    </template>
  </WorkspaceDock>
</template>
