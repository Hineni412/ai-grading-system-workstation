import { apiClient } from './client'
import { decodeOverviewFindings } from './overview-findings'
import { JOB_STATUSES, type JobStatus } from './jobs'
import { isSessionSummary, type SessionSummary } from './sessions'
import {
  hasExactKeys,
  isFiniteNumber,
  isNonnegativeInteger,
  isNullableString,
  isPositiveInteger,
  isRecord,
  requireSessionId,
} from './validation'

export interface WorkbenchProgress {
  total_papers: number
  matched_papers: number
  unmatched_papers: number
  discarded_papers: number
  graded_papers: number
  failed_papers: number
  incomplete_papers?: number
  grading_papers: number
  needs_human_review: number
  absent_students: number
  scan_issue_students: number
  progress_percent: number
}

export interface JobSummary {
  id: number
  job_type: string
  status: JobStatus
  progress: number
  stage: string
  detail: string
  created_at: string
  started_at: string | null
  updated_at: string
  finished_at: string | null
}

export interface WorkbenchReviewSummary {
  question_count: number
  item_count: number
}

export interface TrainingCheck {
  student_id: number
  skill: string
  met: boolean
  date: string
}

export function fetchWorkbenchFindings(id: number, follow: boolean, signal: AbortSignal) {
  const suffix = follow ? '?follow_up=true' : ''
  return apiClient.request('/api/sessions/' + requireSessionId(id) + '/workbench-findings' + suffix, {
    signal,
    decode(value) {
      if (!isRecord(value) || !Array.isArray(value.follow_up)
        || !value.follow_up.every(v => isRecord(v) && isPositiveInteger(v.student_id)
          && typeof v.skill === 'string' && typeof v.met === 'boolean' && typeof v.date === 'string')) {
        throw new Error('无法读取讲评跟进记录')
      }
      return { ...decodeOverviewFindings(value), follow: value.follow_up as TrainingCheck[] }
    },
  })
}

export interface RecentSessionSummary {
  session: SessionSummary
  progress: WorkbenchProgress
  review: WorkbenchReviewSummary
}

export interface WorkbenchOverview {
  current_session: SessionSummary | null
  progress: WorkbenchProgress | null
  review: WorkbenchReviewSummary | null
  anomalies: {
    unmatched_papers: number
    scan_issue_students: number
    failed_papers: number
  } | null
  personal_reports: { current: number; stale: number; missing: number } | null
  recent_jobs: JobSummary[]
  recent_sessions: RecentSessionSummary[]
  updated_at: string
}

export interface SessionAnomaly {
  anomaly_id: string
  anomaly_type: 'unmatched_paper' | 'scan_issue' | 'grading_failed'
  display_name: string
  student_code: string | null
  class_name: string | null
  status: string
  detail: string | null
  created_at: string | null
}

export interface SessionAnomalyResponse {
  items: SessionAnomaly[]
  total: number
  page: number
  page_size: number
  total_pages: number
}



function isWorkbenchProgress(value: unknown): value is WorkbenchProgress {
  if (!isRecord(value)) return false
  const { incomplete_papers, ...progress } = value
  return (
    hasExactKeys(progress, [
      'total_papers', 'matched_papers', 'unmatched_papers', 'discarded_papers', 'graded_papers',
      'failed_papers', 'grading_papers', 'needs_human_review', 'absent_students',
      'scan_issue_students', 'progress_percent',
    ]) &&
    isNonnegativeInteger(value.total_papers) &&
    isNonnegativeInteger(value.matched_papers) &&
    isNonnegativeInteger(value.unmatched_papers) &&
    isNonnegativeInteger(value.discarded_papers) &&
    isNonnegativeInteger(value.graded_papers) &&
    isNonnegativeInteger(value.failed_papers) &&
    (incomplete_papers === undefined || isNonnegativeInteger(incomplete_papers)) &&
    isNonnegativeInteger(value.grading_papers) &&
    isNonnegativeInteger(value.needs_human_review) &&
    isNonnegativeInteger(value.absent_students) &&
    isNonnegativeInteger(value.scan_issue_students) &&
    isFiniteNumber(value.progress_percent) &&
    value.progress_percent >= 0 &&
    value.progress_percent <= 100
  )
}

function isJobSummary(value: unknown): value is JobSummary {
  if (!isRecord(value)) return false
  return (
    hasExactKeys(value, [
      'id', 'job_type', 'status', 'progress', 'stage', 'detail', 'created_at',
      'started_at', 'updated_at', 'finished_at',
    ]) &&
    isPositiveInteger(value.id) &&
    typeof value.job_type === 'string' &&
    value.job_type.trim().length > 0 &&
    typeof value.status === 'string' &&
    JOB_STATUSES.some((status) => status === value.status) &&
    isFiniteNumber(value.progress) &&
    value.progress >= 0 &&
    value.progress <= 1 &&
    typeof value.stage === 'string' &&
    typeof value.detail === 'string' &&
    typeof value.created_at === 'string' &&
    value.created_at.length > 0 &&
    isNullableString(value.started_at) &&
    typeof value.updated_at === 'string' &&
    value.updated_at.length > 0 &&
    isNullableString(value.finished_at)
  )
}

function isRecentSessionSummary(value: unknown): value is RecentSessionSummary {
  return (
    isRecord(value) &&
    hasExactKeys(value, ['session', 'progress', 'review']) &&
    isSessionSummary(value.session) &&
    isWorkbenchProgress(value.progress) &&
    value.review !== null &&
    isNullableSummary(value.review, ['question_count', 'item_count'])
  )
}

function isNullableSummary(value: unknown, keys: string[]): boolean {
  if (value === null) return true
  return (
    isRecord(value) &&
    hasExactKeys(value, keys) &&
    keys.every((key) => isNonnegativeInteger(value[key]))
  )
}

export function decodeWorkbenchOverview(value: unknown): WorkbenchOverview {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, [
      'current_session', 'progress', 'review', 'anomalies', 'recent_jobs',
      'recent_sessions', 'updated_at', 'personal_reports',
    ]) ||
    !(value.current_session === null || isSessionSummary(value.current_session)) ||
    !(value.progress === null || isWorkbenchProgress(value.progress)) ||
    !isNullableSummary(value.review, ['question_count', 'item_count']) ||
    !isNullableSummary(value.personal_reports, ['current', 'stale', 'missing']) ||
    !isNullableSummary(value.anomalies, [
      'unmatched_papers',
      'scan_issue_students',
      'failed_papers',
    ]) ||
    !Array.isArray(value.recent_jobs) ||
    !value.recent_jobs.every(isJobSummary) ||
    !Array.isArray(value.recent_sessions) ||
    !value.recent_sessions.every(isRecentSessionSummary) ||
    typeof value.updated_at !== 'string' ||
    value.updated_at.length === 0
  ) {
    throw new Error('Invalid workbench overview')
  }
  return value as unknown as WorkbenchOverview
}

function isSessionAnomaly(value: unknown): value is SessionAnomaly {
  if (!isRecord(value)) return false
  return (
    hasExactKeys(value, [
      'anomaly_id', 'anomaly_type', 'display_name', 'student_code', 'class_name',
      'status', 'detail', 'created_at',
    ]) &&
    typeof value.anomaly_id === 'string' &&
    value.anomaly_id.length > 0 &&
    (value.anomaly_type === 'unmatched_paper' ||
      value.anomaly_type === 'scan_issue' ||
      value.anomaly_type === 'grading_failed') &&
    typeof value.display_name === 'string' &&
    isNullableString(value.student_code) &&
    isNullableString(value.class_name) &&
    typeof value.status === 'string' &&
    isNullableString(value.detail) &&
    isNullableString(value.created_at)
  )
}

function isValidPage(itemsLength: number, total: unknown, page: unknown, pageSize: unknown, totalPages: unknown): boolean {
  if (!isNonnegativeInteger(total) || !isPositiveInteger(page) || !isPositiveInteger(pageSize) || !isNonnegativeInteger(totalPages)) return false
  const expectedPages = Math.ceil(total / pageSize)
  if (totalPages !== expectedPages || itemsLength > pageSize) return false
  const expectedItems = Math.max(0, Math.min(pageSize, total - (page - 1) * pageSize))
  return itemsLength === expectedItems
}

export function decodeSessionAnomalyResponse(value: unknown): SessionAnomalyResponse {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['items', 'total', 'page', 'page_size', 'total_pages']) ||
    !Array.isArray(value.items) ||
    !value.items.every(isSessionAnomaly) ||
    !isValidPage(value.items.length, value.total, value.page, value.page_size, value.total_pages)
  ) {
    throw new Error('Invalid session anomalies')
  }
  return value as unknown as SessionAnomalyResponse
}

export function fetchWorkbenchOverview(
  sessionId: number | null,
  curriculumVolumeId: string | null = null,
  signal?: AbortSignal,
): Promise<WorkbenchOverview> {
  const query = new URLSearchParams()
  if (sessionId !== null) query.set('session_id', String(requireSessionId(sessionId)))
  query.set('recent_limit', '5')
  query.set('landing', 'true')
  if (curriculumVolumeId) query.set('curriculum_volume_id', curriculumVolumeId)
  return apiClient.request(`/api/workbench/overview?${query.toString()}`, {
    decode: decodeWorkbenchOverview,
    signal,
  })
}

export function fetchSessionAnomalies(
  sessionId: number,
  signal?: AbortSignal,
  page = 1,
): Promise<SessionAnomalyResponse> {
  const query = new URLSearchParams({ page: String(isPositiveInteger(page) ? page : 1), page_size: '100' })
  return apiClient.request(
    `/api/sessions/${requireSessionId(sessionId)}/anomalies?${query.toString()}`,
    {
      decode: (value) => {
        const response = decodeSessionAnomalyResponse(value)
        if (response.page !== page) throw new Error('Invalid session anomalies')
        return response
      },
      signal,
    },
  )
}
