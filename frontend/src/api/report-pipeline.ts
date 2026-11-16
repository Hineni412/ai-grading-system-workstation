import { apiClient } from './client'
import { decodeJobResponse, type JobResponse } from './jobs'
import {
  isNonnegativeInteger,
  isNullableString,
  isRecord,
} from './validation'

export interface ReportPipelineCausesStatus {
  pending_questions: number
  pending_question_ids: string[]
  total_questions: number
  call_count: number
  estimated_tokens: number
}

export interface ReportPipelinePersonalStatus {
  pending: number
  total: number
  call_count: number
  cache_hits: number
  estimated_tokens: number
}

export interface ReportPipelineThemesStatus {
  pending_patterns: number
  call_count: number
  estimated_tokens: number
}

export interface ReportPipelineStatus {
  auto_generate: boolean
  configured: boolean
  service_name: string | null
  model_name: string | null
  active_job_id: number | null
  review_pending: number
  causes: ReportPipelineCausesStatus
  personal_reports: ReportPipelinePersonalStatus
  themes: ReportPipelineThemesStatus
  complete: boolean
}

function decodeActiveJobId(value: unknown): number | null {
  if (typeof value === 'number' && Number.isSafeInteger(value) && value > 0) return value
  if (typeof value === 'string' && /^\d+$/.test(value)) {
    const parsed = Number(value)
    if (Number.isSafeInteger(parsed) && parsed > 0) return parsed
  }
  return null
}

function decodeStatus(value: unknown): ReportPipelineStatus {
  if (
    !isRecord(value)
    || typeof value.auto_generate !== 'boolean'
    || typeof value.configured !== 'boolean'
    || !isNullableString(value.service_name)
    || !isNullableString(value.model_name)
    || !isNonnegativeInteger(value.review_pending)
    || !isRecord(value.causes)
    || !isNonnegativeInteger(value.causes.pending_questions)
    || !Array.isArray(value.causes.pending_question_ids)
    || !value.causes.pending_question_ids.every(id => typeof id === 'string')
    || !isNonnegativeInteger(value.causes.total_questions)
    || !isNonnegativeInteger(value.causes.call_count)
    || !isNonnegativeInteger(value.causes.estimated_tokens)
    || !isRecord(value.personal_reports)
    || !isNonnegativeInteger(value.personal_reports.pending)
    || !isNonnegativeInteger(value.personal_reports.total)
    || !isNonnegativeInteger(value.personal_reports.call_count)
    || !isNonnegativeInteger(value.personal_reports.cache_hits)
    || !isNonnegativeInteger(value.personal_reports.estimated_tokens)
    || !isRecord(value.themes)
    || !isNonnegativeInteger(value.themes.pending_patterns)
    || !isNonnegativeInteger(value.themes.call_count)
    || !isNonnegativeInteger(value.themes.estimated_tokens)
    || typeof value.complete !== 'boolean'
  ) {
    throw new Error('Invalid report pipeline status')
  }
  return {
    auto_generate: value.auto_generate,
    configured: value.configured,
    service_name: value.service_name,
    model_name: value.model_name,
    active_job_id: decodeActiveJobId(value.active_job_id),
    review_pending: value.review_pending,
    causes: value.causes as unknown as ReportPipelineCausesStatus,
    personal_reports: value.personal_reports as unknown as ReportPipelinePersonalStatus,
    themes: value.themes as unknown as ReportPipelineThemesStatus,
    complete: value.complete,
  }
}

function requireSessionId(sessionId: number): number {
  if (!Number.isSafeInteger(sessionId) || sessionId <= 0) {
    throw new Error('Invalid session id')
  }
  return sessionId
}

export function reportPipelineOutcome(result: JobResponse['result']): string {
  const causes = isRecord(result.causes) ? result.causes : {}
  const personal = isRecord(result.personal_reports) ? result.personal_reports : {}
  const saved = Array.isArray(causes.saved_question_ids)
    ? causes.saved_question_ids.filter((id): id is string => typeof id === 'string')
    : []
  const failed = Array.isArray(causes.failed_question_ids)
    ? causes.failed_question_ids.filter((id): id is string => typeof id === 'string')
    : []
  const auxiliary = Array.isArray(causes.auxiliary_failed_question_ids)
    ? causes.auxiliary_failed_question_ids.filter((id): id is string => typeof id === 'string')
    : []
  const themes = isRecord(causes.themes) ? causes.themes : {}
  const notes: string[] = []
  if (saved.length) notes.push(`已保存 ${saved.join('、')} 的错因`)
  if (causes.status === 'error') notes.push('错因整理中断')
  if (failed.length) notes.push(`这些题的本次错因整理未完成：${failed.join('、')}`)
  else if (typeof causes.failed_questions === 'number' && causes.failed_questions > 0) {
    notes.push(`${causes.failed_questions} 道题的错因整理未完成`)
  }
  if (auxiliary.length) notes.push(`附带资料保存失败：${auxiliary.join('、')}`)
  if (themes.status === 'failed') notes.push('错法主题归类未完成')
  if (typeof personal.failed === 'number' && personal.failed > 0) {
    notes.push(`${personal.failed} 人的个人报告未完成生成`)
  }
  if (typeof personal.render_failed === 'number' && personal.render_failed > 0) {
    const saved = typeof personal.generated === 'number' && personal.generated > 0
      ? `已生成 ${personal.generated} 份个人报告正文，` : ''
    notes.push(`${saved}临时 HTML 渲染失败 ${personal.render_failed} 份`)
  }
  return notes.join('。')
}

export const reportPipelineApi = {
  async getStatus(sessionId: number, signal?: AbortSignal, regenerateExisting = false): Promise<ReportPipelineStatus> {
    const id = requireSessionId(sessionId)
    return apiClient.request(`/api/sessions/${id}/report-pipeline${regenerateExisting ? "?regenerate_existing=true" : ""}`, {
      decode: decodeStatus,
      signal,
    })
  },

  async start(sessionId: number, signal?: AbortSignal, regenerateExisting = false): Promise<JobResponse> {
    const id = requireSessionId(sessionId)
    return apiClient.request(`/api/sessions/${id}/report-pipeline`, {
      method: 'POST',
      body: { regenerate_existing: regenerateExisting },
      decode: decodeJobResponse,
      signal,
    })
  },
}
