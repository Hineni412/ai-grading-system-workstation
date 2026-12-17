import { computed, onBeforeUnmount, ref, watch, type Ref } from 'vue'
import { TERMINAL_JOB_STATUSES, type JobResponse } from '../../api/jobs'
import { taskCount } from '../../composables/workspace-dock'
import { useJobStore } from '../../stores/jobs'
import { needsAttention } from './task-center-format'

type Tab = 'current' | 'muted' | 'history'

export function useTaskGroups(open: Ref<boolean>) {
  const jobs = useJobStore()
  const tab = ref<Tab>('current')
  const expanded = ref(false)
  const pinnedId = ref<number>()
  const undoIds = ref<number[]>([])
  const now = ref(Date.now())
  let clock: ReturnType<typeof setTimeout>
  const visible = computed(() => [...jobs.references.values()].filter(ref => !ref.dismissedAt))
  const failedReads = computed(() => visible.value.filter(ref => !jobs.jobs[ref.id] && jobs.syncErrors[ref.id]).length)
  const entries = computed(() => visible.value.map(ref => jobs.jobs[ref.id])
    .filter((job): job is JobResponse => !!job)
    .sort((a, b) => b.id - a.id))

  function tick() {
    now.value = Date.now()
    clock = setTimeout(tick, open.value ? 1000 : 60_000)
  }
  watch([open, () => entries.value.length > 0], ([, any]) => {
    clearTimeout(clock)
    if (any) tick()
  }, { immediate: true })
  onBeforeUnmount(() => { clearTimeout(clock); taskCount.value = 0 })

  const stale = (job: JobResponse) => !TERMINAL_JOB_STATUSES.has(job.status) && job.status !== 'paused'
    && now.value - Date.parse(job.updated_at) >= 15 * 60_000
  const needsReview = (job: JobResponse) => needsAttention(job) || stale(job)
    || (!TERMINAL_JOB_STATUSES.has(job.status) && !!jobs.syncErrors[job.id])
  const completed = computed(() => entries.value.filter(job => TERMINAL_JOB_STATUSES.has(job.status) && !needsAttention(job))
    .sort((a, b) => Date.parse(b.finished_at ?? b.updated_at) - Date.parse(a.finished_at ?? a.updated_at) || b.id - a.id))
  watch(completed, list => {
    if (list.length > 20) jobs.dismiss(list.slice(20).map(job => job.id))
  }, { immediate: true })

  const isMuted = (job: JobResponse) => jobs.references.get(job.id)?.mutedStatus === job.status
  const muted = computed(() => entries.value.filter(isMuted))
  // Once a stalled task reports progress again, the old reminder no longer applies.
  watch(() => muted.value.filter(job => !needsReview(job)), resumed => {
    if (resumed.length) jobs.setMuted(resumed.map(job => job.id), false)
  }, { immediate: true })
  const attention = computed(() => entries.value.filter(job => needsReview(job) && !isMuted(job)))
  const today = computed(() => new Date(now.value).setHours(0, 0, 0, 0))
  const older = computed(() => attention.value.filter(job => Date.parse(job.finished_at ?? job.updated_at) < today.value))
  const recent = computed(() => attention.value.filter(job => !older.value.includes(job)))
  const active = computed(() => entries.value.filter(job => !TERMINAL_JOB_STATUSES.has(job.status)
    && !needsReview(job) && !isMuted(job)))
  const featured = computed(() => active.value.find(job => job.id === pinnedId.value) ?? active.value[0])
  watch(() => recent.value.length + active.value.length, count => { taskCount.value = count }, { immediate: true })
  const tabs = computed(() => [
    { id: 'current', label: '当前', count: recent.value.length + older.value.length + active.value.length },
    { id: 'muted', label: '已收起', count: muted.value.length },
    { id: 'history', label: '历史记录', count: null },
  ] as const)
  const groups = computed(() => {
    if (tab.value === 'muted') return [{ title: '已收起', items: muted.value }]
    if (tab.value === 'history') return [{ title: '最近完成', items: completed.value }]
    return [
      { title: '需要处理', items: recent.value },
      { title: '较早提醒', items: older.value },
      { title: '进行中', items: active.value },
    ]
  })
  const displayed = computed(() => groups.value.flatMap(group =>
    group.title === '较早提醒' && !expanded.value ? [] : group.items))

  function mute(items: JobResponse[]) {
    undoIds.value = items.map(job => job.id)
    jobs.setMuted(undoIds.value, true)
  }
  function restore(ids: number[]) {
    jobs.setMuted(ids, false)
    undoIds.value = []
    tab.value = 'current'
    expanded.value = true
  }
  watch(open, show => {
    if (!show) { undoIds.value = []; expanded.value = false }
    else tab.value = !attention.value.length && !active.value.length && !failedReads.value ? 'history' : 'current'
  })
  return { tab, tabs, expanded, pinnedId, undoIds, now, failedReads, displayed, completed, recent, active,
    featured, groups, mute, restore, stale }
}
