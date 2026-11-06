import { computed, onBeforeUnmount, ref, watch, type Ref } from 'vue'
import { isAmbiguousWriteError } from '../../api/errors'
import { exportsApi } from '../../api/exports'
import { jobApi, TERMINAL_JOB_STATUSES, type JobResponse } from '../../api/jobs'
import { previewWrongQuestionBooks, submitWrongQuestionBooks, type WrongQuestionBookPreview } from '../../api/students'
import { isRecord } from '../../api/validation'
import { useJobStore } from '../../stores/jobs'

export function useWrongQuestionBookExport(scope: () => { studentIds: string[]; volumeId: string; scopeKeys: string[] },
  selectedSessions: Ref<number[] | null>, includeSourceLabel: Ref<boolean>, includeAnswerSpace: Ref<boolean>,
  jobId: Ref<number | null> = ref(null), format: Ref<'pdf' | 'docx'> = ref('pdf'),
  filterCurrentNeeds: Ref<boolean> = ref(true)) {
  const preview = ref<WrongQuestionBookPreview | null>(null)
  const loading = ref(false), submitting = ref(false), downloading = ref(false), downloaded = ref(false)
  const message = ref('')
  const restoringJobId = ref<number | null>(null)
  const jobs = useJobStore()
  let controller: AbortController | null = null
  let timer: ReturnType<typeof setTimeout> | null = null
  let lastPreviewKey = ''
  let lastScopeKey = ''
  let knownSessionIds: number[] = []
  const normalizedScope = computed(() => ({ curriculum_volume_id: scope().volumeId,
    student_ids: [...new Set(scope().studentIds.map(Number).filter(id => Number.isSafeInteger(id) && id > 0))].sort((a, b) => a - b),
    scope_keys: [...new Set(scope().scopeKeys)].sort() }))
  const previewKey = computed(() => JSON.stringify([normalizedScope.value, selectedSessions.value, filterCurrentNeeds.value]))
  const job = computed(() => jobId.value === null ? null : jobs.jobs[jobId.value] ?? null)
  const busy = computed(() => submitting.value || (jobId.value !== null && restoringJobId.value === jobId.value)
    || Boolean(job.value && !TERMINAL_JOB_STATUSES.has(job.value.status)))
  const result = computed(() => job.value?.result ?? {})
  const missing = computed(() => job.value?.status === 'succeeded'
    ? (Array.isArray(result.value.missing_items) ? result.value.missing_items.filter(isRecord) : []) : preview.value?.missing_items ?? [])
  const emptyStudents = computed(() => job.value?.status === 'succeeded'
    ? (Array.isArray(result.value.empty_students) ? result.value.empty_students.filter(isRecord) : []) : preview.value?.empty_students ?? [])
  const failedStudents = computed(() => Array.isArray(result.value.failed_students) ? result.value.failed_students.filter(isRecord) : [])
  const canSelect = computed(() => jobId.value === null)
  async function refreshJob(id = jobId.value) {
    if (id === null) return
    restoringJobId.value = id
    message.value = ''
    try {
      if (jobs.references.has(id)) await jobs.refresh(id)
      else {
        const restored = await jobApi.getJob(id)
        if (restored.job_type !== 'wrong_question_export') throw new Error('Unexpected export task')
        jobs.track(restored, { announce: false })
      }
    } catch {
      if (jobId.value === id) message.value = '导出任务暂时无法读取，请查询任务后重试。'
    } finally { if (restoringJobId.value === id) restoringJobId.value = null }
  }
  function acceptJob(value: JobResponse) { jobs.track(value); jobId.value = value.id; message.value = '' }
  async function loadPreview() {
    controller?.abort()
    if (!normalizedScope.value.student_ids.length || !normalizedScope.value.curriculum_volume_id) { preview.value = null; loading.value = false; return }
    const active = new AbortController(); controller = active
    const key = previewKey.value
    const scopeKey = JSON.stringify(normalizedScope.value)
    const scopeChanged = scopeKey !== lastScopeKey
    const previousSelection = selectedSessions.value
    const excluded = new Set(knownSessionIds.filter(id => previousSelection !== null && !previousSelection.includes(id)))
    loading.value = true; message.value = ''
    try {
      let response = await previewWrongQuestionBooks({ ...normalizedScope.value, session_ids: scopeChanged ? null : previousSelection,
        filter_current_needs: filterCurrentNeeds.value }, active.signal)
      if (active.signal.aborted || key !== previewKey.value) return
      if (scopeChanged || previousSelection === null) {
        const available = response.sessions.map(session => session.session_id)
        const selected = available.filter(id => knownSessionIds.length ? !excluded.has(id) : previousSelection === null || previousSelection.includes(id))
        knownSessionIds = available
        lastScopeKey = scopeKey
        selectedSessions.value = selected
        lastPreviewKey = previewKey.value
        if (selected.length !== available.length) {
          response = await previewWrongQuestionBooks({ ...normalizedScope.value, session_ids: selected,
            filter_current_needs: filterCurrentNeeds.value }, active.signal)
          if (active.signal.aborted || lastPreviewKey !== previewKey.value) return
        }
      }
      preview.value = response
      lastPreviewKey = previewKey.value
    } catch {
      if (active.signal.aborted) return
      preview.value = null; message.value = '导出范围暂时无法读取，请重新加载。'
    } finally { if (controller === active) { controller = null; loading.value = false } }
  }
  async function submit() {
    if (!preview.value || !preview.value.question_count || loading.value || busy.value || !selectedSessions.value?.length) return
    submitting.value = true; message.value = ''
    try { acceptJob(await submitWrongQuestionBooks({ ...normalizedScope.value, session_ids: [...selectedSessions.value],
      include_source_label: includeSourceLabel.value, include_answer_space: includeAnswerSpace.value, format: format.value,
      filter_current_needs: filterCurrentNeeds.value })) }
    catch (error) {
      message.value = isAmbiguousWriteError(error)
        ? '导出结果未能确认，请先到任务中心核对是否已生成，再决定是否重新导出。'
        : '导出未提交成功，请刷新范围后重试。'
    } finally { submitting.value = false }
  }
  async function download() {
    if (!job.value || downloading.value || downloaded.value) return
    const downloadingJobId = job.value.id
    downloading.value = true; message.value = ''
    try {
      const file = await exportsApi.downloadJobFile(downloadingJobId)
      const url = URL.createObjectURL(file.blob), link = document.createElement('a')
      link.href = url; link.download = file.filename; link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
      if (jobId.value === downloadingJobId) downloaded.value = true
      await jobs.refresh(downloadingJobId)
    } catch { if (jobId.value === downloadingJobId) message.value = '下载未完成或文件已过期，请查询任务后重试；需要时可重新导出。' }
    finally { downloading.value = false }
  }
  function reset() {
    jobId.value = null; downloaded.value = false; lastPreviewKey = ''; void loadPreview()
  }
  watch(previewKey, key => {
    if (jobId.value !== null) return
    if (key === lastPreviewKey) return
    controller?.abort(); if (timer) clearTimeout(timer)
    loading.value = Boolean(normalizedScope.value.student_ids.length)
    timer = setTimeout(() => { timer = null; void loadPreview() }, 300)
  }, { immediate: true })
  watch(jobId, id => {
    downloaded.value = false
    if (id === null) return
    controller?.abort(); if (timer) { clearTimeout(timer); timer = null }
    loading.value = false
    void refreshJob(id)
  }, { immediate: true })
  onBeforeUnmount(() => { controller?.abort(); if (timer) clearTimeout(timer) })
  return { preview, loading, submitting, downloading, downloaded, message, jobId, job, jobs, busy, result,
    missing, emptyStudents, failedStudents, canSelect, refreshJob, loadPreview, submit, download, reset }
}
