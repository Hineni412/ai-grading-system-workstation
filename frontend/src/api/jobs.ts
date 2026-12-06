import { apiClient } from './client'
import { isNullableString, isRecord, requireSessionId } from './validation'

export const JOB_STATUSES = [
  'queued',
  'running',
  'paused',
  'succeeded',
  'failed',
  'cancelled',
] as const

export type JobStatus = (typeof JOB_STATUSES)[number]

export const TERMINAL_JOB_STATUSES = new Set<JobStatus>([
  'succeeded',
  'failed',
  'cancelled',
])

export interface JobResponse {
  id: number
  job_type: string
  payload: Record<string, unknown>
  result: Record<string, unknown>
  status: JobStatus
  progress: number
  stage: string
  detail: string
  error: string | null
  cancel_requested: boolean
  created_at: string
  started_at: string | null
  updated_at: string
  finished_at: string | null
}


export interface ChapterTypeJobSummary {
  note: string
  chapters: { label: string; newTypeCount: number; questionCount: number; unclassifiedCount: number; types: { name: string; questionCount: number }[] }[]
}

/** Only public chapter counts and type names are shown in parent task results. */
export function chapterTypeJobSummary(parent: JobResponse | null, jobs: Readonly<Record<number, JobResponse>>): ChapterTypeJobSummary | null {
  if (!parent) return null
  const syncId = parent.result.question_bank_sync_job_id
  const directId = parent.result.chapter_type_job_id
  const source = Number.isSafeInteger(directId) && Number(directId) > 0 ? parent
    : Number.isSafeInteger(syncId) && Number(syncId) > 0 ? jobs[Number(syncId)] ?? parent : parent
  const id = source.result.chapter_type_job_id
  const child = parent.job_type === 'chapter_type_organize' ? parent
    : Number.isSafeInteger(id) && Number(id) > 0 ? jobs[Number(id)] : undefined
  const state = source.result.chapter_type_state
  if (!child && !(Number.isSafeInteger(id) && Number(id) > 0) && typeof state !== 'string') return null
  const empty = (note: string): ChapterTypeJobSummary => ({ note, chapters: [] })
  if (child?.result.outcome === 'failed') return empty('题型整理未完成，原标准已保留。')
  if (state === 'submission_failed') return empty('整理任务未能确认提交；不会自动追加请求。')
  if (child?.status === 'failed' || child?.result.outcome === 'outcome_unknown') return empty('题型整理任务状态需要核对；不会自动追加请求。')
  if (child?.status === 'cancelled') return empty('题型整理已取消；请核对现有标准，不会自动追加请求。')
  if (child?.status !== 'succeeded') return empty(child?.status === 'running' ? '题型整理进行中。' : child?.status === 'paused' ? '题型整理已暂停。' : '等待题型整理完成。')
  if (child.result.outcome === 'skipped') return empty('本次可用题目尚未达到章节整理条件，原标准保持。')
  if (child.result.outcome === 'ready_for_review') return empty('题型建议已保存，请到题库“待处理 → 需要你处理”确认后发布。')
  if (child.result.outcome === 'matched_existing') return empty('已匹配已有题型，本次没有新增词条。')
  if (child.result.outcome !== 'published') return empty('题型整理已结束，请核对整理结果。')
  const count = (value: unknown) => Number.isSafeInteger(value) && Number(value) >= 0 ? Number(value) : 0
  const chapters = (Array.isArray(child.result.chapter_summaries) ? child.result.chapter_summaries : [])
    .filter(isRecord).filter(item => typeof item.label === 'string')
    .map(item => ({ label: String(item.label), newTypeCount: count(item.new_type_count), questionCount: count(item.question_count),
      unclassifiedCount: count(item.unclassified_count), types: (Array.isArray(item.types) ? item.types : [])
        .filter(isRecord).filter(type => typeof type.name === 'string').map(type => ({ name: String(type.name), questionCount: count(type.question_count) })) }))
  return { note: '本次章节题型已整理。', chapters }
}

export interface JobApi {
  listActiveJobs(): Promise<JobIdListResponse>
  getJob(id: number, signal?: AbortSignal): Promise<JobResponse>
  cancelJob(id: number, signal?: AbortSignal): Promise<JobResponse>
  getJobStatusBatch(ids: number[], signal?: AbortSignal): Promise<JobStatusBatchItem[]>
}

export interface JobStatusBatchItem {
  id: number
  found: boolean
  job: JobResponse | null
}

interface JobIdListResponse {
  items: Array<{ id: number; job_type: string }>
}

type TaskUpdate =
  | ['job', number]
  | ['paper-batch', string, string]
  | ['assessment', string, number]
  | ['semester-mastery', string]
  | ['question-bank', 'paper-delete']

type TaskUpdateListener = (updates: TaskUpdate[] | null) => void
const taskListeners = new Set<{ receive: TaskUpdateListener; disconnected?: () => void }>()
let taskSource: EventSource | null = null
let taskSourceReady = false
let reconnectTimer: ReturnType<typeof setTimeout> | undefined
let reconnectDelay = 1000

function connectTaskSource(): void {
  if (!taskListeners.size || taskSource || reconnectTimer !== undefined || typeof EventSource === 'undefined') return
  const source = new EventSource('/api/jobs/events')
  taskSource = source
  source.addEventListener('ready', () => {
    if (source !== taskSource) return
    taskSourceReady = true
    reconnectDelay = 1000
    for (const entry of taskListeners) entry.receive(null)
  })
  source.onmessage = (event: MessageEvent<string>) => {
    if (source !== taskSource) return
    const updates: unknown = JSON.parse(event.data)
    if (!Array.isArray(updates)) return
    const data = updates.filter((update): update is TaskUpdate => Array.isArray(update)
      && ((update[0] === 'job' && Number.isSafeInteger(update[1]))
        || (update[0] === 'paper-batch' && typeof update[1] === 'string' && typeof update[2] === 'string')
        || (update[0] === 'assessment' && typeof update[1] === 'string' && Number.isSafeInteger(update[2]))
        || (update[0] === 'semester-mastery' && typeof update[1] === 'string')
        || (update[0] === 'question-bank' && update[1] === 'paper-delete')))
    for (const entry of taskListeners) entry.receive(data)
  }
  source.onerror = () => {
    if (source !== taskSource) return
    taskSourceReady = false
    for (const entry of taskListeners) entry.disconnected?.()
    // Native reconnection handles a dropped stream. HTTP errors can close it permanently.
    if (source.readyState === EventSource.CLOSED) {
      taskSource = null
      reconnectTimer = setTimeout(() => { reconnectTimer = undefined; connectTaskSource() }, reconnectDelay)
      reconnectDelay = Math.min(30_000, reconnectDelay * 2)
    }
  }
}

/** A null update means the stream is ready. Consumers reread what they follow. */
export function subscribeTaskUpdates(receive: TaskUpdateListener, disconnected?: () => void): () => void {
  const listener = { receive, disconnected }
  taskListeners.add(listener)
  if (taskSourceReady) queueMicrotask(() => {
    if (taskSourceReady && taskListeners.has(listener)) receive(null)
  })
  connectTaskSource()
  return () => {
    taskListeners.delete(listener)
    if (taskListeners.size) return
    taskSource?.close()
    taskSource = null
    taskSourceReady = false
    clearTimeout(reconnectTimer)
    reconnectTimer = undefined
    reconnectDelay = 1000
  }
}

function isJobStatus(value: unknown): value is JobStatus {
  return typeof value === 'string' && JOB_STATUSES.some((status) => status === value)
}

export function decodeJobResponse(value: unknown): JobResponse {
  if (
    !isRecord(value) ||
    !Number.isSafeInteger(value.id) ||
    Number(value.id) <= 0 ||
    typeof value.job_type !== 'string' ||
    !value.job_type.trim() ||
    !isRecord(value.payload) ||
    !isRecord(value.result) ||
    !isJobStatus(value.status) ||
    typeof value.progress !== 'number' ||
    !Number.isFinite(value.progress) ||
    typeof value.stage !== 'string' ||
    typeof value.detail !== 'string' ||
    !isNullableString(value.error) ||
    typeof value.cancel_requested !== 'boolean' ||
    typeof value.created_at !== 'string' ||
    !value.created_at ||
    !isNullableString(value.started_at) ||
    typeof value.updated_at !== 'string' ||
    !value.updated_at ||
    !isNullableString(value.finished_at)
  ) {
    throw new Error('Invalid Job response')
  }
  return value as unknown as JobResponse
}

function requireJobId(id: number): number {
  if (!Number.isSafeInteger(id) || id <= 0) throw new Error('Invalid Job id')
  return id
}

function decodeJobStatusBatch(value: unknown): JobStatusBatchItem[] {
  if (!isRecord(value) || !Array.isArray(value.items)) {
    throw new Error('Invalid job status batch response')
  }
  return value.items.map((item) => {
    if (
      !isRecord(item) ||
      !Number.isSafeInteger(item.id) ||
      Number(item.id) <= 0 ||
      typeof item.found !== 'boolean'
    ) {
      throw new Error('Invalid job status batch response')
    }
    if (item.found) {
      return { id: Number(item.id), found: true, job: decodeJobResponse(item.job) }
    }
    if (item.job !== null && item.job !== undefined) {
      throw new Error('Invalid job status batch response')
    }
    return { id: Number(item.id), found: false, job: null }
  })
}

export function decodeJobIdList(value: unknown): JobIdListResponse {
  if (
    !isRecord(value)
    || !Array.isArray(value.items)
    || !value.items.every((item) => (
      isRecord(item)
      && Number.isSafeInteger(item.id)
      && Number(item.id) > 0
      && typeof item.job_type === 'string'
      && item.job_type.trim().length > 0
    ))
  ) {
    throw new Error('Invalid job list response')
  }
  return {
    items: value.items.map((item) => ({
      id: Number(item.id),
      job_type: String(item.job_type),
    })),
  }
}

export async function findLatestJob(
  sessionId: number,
  jobType: string,
  signal?: AbortSignal,
): Promise<JobResponse | null> {
  requireSessionId(sessionId)
  const cleanJobType = jobType.trim()
  if (!cleanJobType) throw new Error('Invalid job type')
  const query = new URLSearchParams({
    session_id: String(sessionId),
    job_type: cleanJobType,
    page: '1',
    page_size: '1',
  })
  const page = await apiClient.request(`/api/jobs?${query.toString()}`, {
    decode: decodeJobIdList,
    signal,
  })
  const summary = page.items[0]
  if (!summary || summary.job_type !== cleanJobType) return null
  return jobApi.getJob(summary.id, signal)
}

export const jobApi: JobApi = {
  async listActiveJobs() {
    return apiClient.request('/api/jobs?status=queued&status=running&status=paused&page_size=50', {
      decode: decodeJobIdList,
    })
  },
  async getJob(id, signal) {
    const jobId = requireJobId(id)
    return apiClient.request(`/api/jobs/${jobId}`, {
      decode: decodeJobResponse,
      signal,
    })
  },
  async getJobStatusBatch(ids, signal) {
    const unique = [...new Set(ids.map(requireJobId))]
    if (unique.length === 0 || unique.length > 50) {
      throw new Error('Invalid job id batch')
    }
    return apiClient.request('/api/jobs/status-batch', {
      method: 'POST', readOnly: true,
      body: { ids: unique },
      decode: decodeJobStatusBatch,
      signal,
    })
  },
  async cancelJob(id, signal) {
    const jobId = requireJobId(id)
    return apiClient.request(`/api/jobs/${jobId}/cancel`, {
      method: 'POST',
      decode: decodeJobResponse,
      signal,
    })
  },
}
