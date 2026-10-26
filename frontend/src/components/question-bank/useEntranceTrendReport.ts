import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { entranceTrendsApi, type TrendPreview, type TrendWorkspace } from '../../api/entrance-trends'
import { ApiError } from '../../api/errors'
import { TERMINAL_JOB_STATUSES } from '../../api/jobs'
import { useJobStore } from '../../stores/jobs'

const PENDING_KEY = 'question-bank:entrance-trend-request:v1'

export function useEntranceTrendReport() {
  const jobs = useJobStore()
  const workspace = ref<TrendWorkspace | null>(null)
  const loading = ref(true)
  const preparing = ref(false)
  const submitting = ref(false)
  const error = ref('')
  const preview = ref<TrendPreview | null>(null)
  const confirmOpen = ref(false)
  const pendingRequest = ref(localStorage.getItem(PENDING_KEY) || '')
  let controller: AbortController | null = null
  let disposed = false
  const jobId = ref<number | null>(null)
  const job = computed(() => jobId.value ? jobs.jobs[jobId.value] : undefined)
  const jobStatus = computed(() => job.value?.status ?? workspace.value?.job_status)
  const running = computed(() => jobStatus.value === 'queued' || jobStatus.value === 'running')
  const failure = computed(() => {
    if (jobStatus.value !== 'failed' && jobStatus.value !== 'cancelled') return ''
    return job.value?.error || workspace.value?.job_error || '本次分析未完成。已有报告仍可查看。'
  })

  async function load() {
    controller?.abort()
    const request = new AbortController()
    controller = request
    loading.value = true
    error.value = ''
    try {
      const result = await entranceTrendsApi.get(request.signal)
      if (request.signal.aborted) return
      workspace.value = result
      jobId.value = result.job_id
      if (result.job_id && !jobs.jobs[result.job_id]) {
        await jobs.refresh(result.job_id)
        const snapshot = jobs.jobs[result.job_id]
        if (snapshot) jobs.track(snapshot, { announce: false })
        if (snapshot && TERMINAL_JOB_STATUSES.has(snapshot.status) && snapshot.status !== result.job_status) {
          workspace.value = await entranceTrendsApi.get(request.signal)
        }
      }
    } catch (e) {
      if (!request.signal.aborted) error.value = e instanceof Error ? e.message : '报告暂时无法读取'
    } finally { if (!request.signal.aborted) loading.value = false }
  }

  async function prepare() {
    if (preparing.value || submitting.value || running.value || pendingRequest.value) return
    preparing.value = true
    error.value = ''
    try {
      preview.value = await entranceTrendsApi.prepare()
      if (!disposed) confirmOpen.value = true
    } catch (e) { error.value = e instanceof Error ? e.message : '分析范围准备失败' }
    finally { preparing.value = false }
  }

  function clearPending() {
    localStorage.removeItem(PENDING_KEY)
    pendingRequest.value = ''
  }
  async function submit(recover = false) {
    if (submitting.value) return
    const id = recover ? pendingRequest.value : preview.value?.request_id
    if (!id) return
    submitting.value = true
    error.value = ''
    try {
      // Save the confirmed ID before any network write; uncertain responses reuse it.
      localStorage.setItem(PENDING_KEY, id)
      pendingRequest.value = id
      const result = await entranceTrendsApi.submit(id)
      jobId.value = result.id
      jobs.track(result, { announce: true })
      clearPending()
      confirmOpen.value = false
      preview.value = null
      await load()
    } catch (e) {
      if (e instanceof ApiError && e.status !== null && e.status >= 400 && e.status < 500) {
        clearPending()
        preview.value = null
        error.value = e instanceof Error ? e.message : '提交失败，请重新查看生成范围'
      } else {
        error.value = '提交结果暂未确认。请继续原请求，系统会找回同一任务。'
      }
      confirmOpen.value = false
    } finally { submitting.value = false }
  }

  watch(() => job.value?.status, (next, previous) => {
    if (next && next !== previous && TERMINAL_JOB_STATUSES.has(next) && !loading.value) void load()
  })
  onMounted(() => void load())
  onBeforeUnmount(() => { disposed = true; controller?.abort() })
  return { workspace, loading, preparing, submitting, error, preview, confirmOpen,
    pendingRequest, running, failure, job, load, prepare, submit }
}
