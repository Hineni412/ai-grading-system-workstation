import { apiClient } from './client'
import { decodeJobResponse, type JobResponse } from './jobs'
import { isNonnegativeInteger, isRecord } from './validation'

export type ClassificationField = 'types' | 'knowledge' | 'skills' | 'ability' | 'method' | 'thought' | 'model' | 'special_type'
export interface ClassificationItem {
  key: string; field: ClassificationField; question_ids: number[]; question_number: string
  paper_title: string; reason: string; proposed_name: string
  point_ids?: string[]
  point_reasons?: Record<string, string>
  evidence_version_id?: string | null
}
export interface ClassificationReviewJob {
  job_id: number; field: ClassificationField; label: string; question_count: number; proposal_count: number
}
export interface TypeReviewJob { job_id: number; source: string; volume_id: string | null; proposal_count: number }
export interface TaxonomyReviewOperationSummary {
  operation_id: string
  taxonomy_revision: number
  status: 'applying' | 'partial' | 'undoing' | 'applied'
  applied_question_count: number
  remaining_question_count: number
  undo_status: 'available' | 'completed'
}
export interface ClassificationOverview {
  fields: { key: ClassificationField; label: string; question_count: number; ready_question_count?: number; item_count: number; items: ClassificationItem[]; question_ids: number[] }[]
  question_count: number; question_meta: Record<string, { number: string; paper: string }>
  legacy_skill_reviews?: { volume_id: string; proposal_count: number }[]
  taxonomy_review_operations?: TaxonomyReviewOperationSummary[]
  taxonomy_review_operations_total?: number
  taxonomy_review_operations_offset?: number
  notices: string[]; review_jobs: ClassificationReviewJob[]; type_review_jobs: TypeReviewJob[]
}
export interface ClassificationPreparation {
  field: ClassificationField; label: string; question_ids: number[]; item_keys: string[]
  input_fingerprint: string; base_release_id: string; model_name?: string | null; question_count: number; item_count: number; planned_requests: number
}
interface ClassificationRequest {
  field: ClassificationField
  item_keys: string[]
  input_fingerprint: string
  client_request_token: string
}
export interface ClassificationGroup {
  id: string; action: 'existing' | 'new' | 'keep' | 'not_applicable'; target_id: string; name: string; definition: string
  include_scope: string; exclude_scope: string; section_id: string; section_label: string; reason: string
  members: string[]; question_ids: number[]; question_count: number
  evidence: { id: string; question_id: number; target: string }[]
}
export interface ClassificationResult {
  outcome?: string; groups?: ClassificationGroup[]; field?: ClassificationField; label?: string
  assigned_count?: number; published_count?: number; confirmed_count?: number; excluded?: { id: number; reason: string }[]
}
function isReviewOperationSummary(value: unknown): value is TaxonomyReviewOperationSummary {
  return isRecord(value) && typeof value.operation_id === 'string' && value.operation_id.trim().length > 0
    && (value.status === 'applying' || value.status === 'partial' || value.status === 'undoing' || value.status === 'applied')
    && isNonnegativeInteger(value.taxonomy_revision) && isNonnegativeInteger(value.applied_question_count)
    && isNonnegativeInteger(value.remaining_question_count)
    && (value.undo_status === 'available' || value.undo_status === 'completed')
}
function decodeOverview(value: unknown): ClassificationOverview {
  if (!isRecord(value) || !Array.isArray(value.fields) || !isRecord(value.question_meta)
    || !Array.isArray(value.review_jobs) || !Array.isArray(value.type_review_jobs) || !Array.isArray(value.notices)
    || !Number.isSafeInteger(value.question_count) || !value.fields.every(f => isRecord(f)
      && typeof f.key === 'string' && typeof f.label === 'string' && Array.isArray(f.items)
      && Array.isArray(f.question_ids) && Number.isSafeInteger(f.question_count))) throw new Error('Invalid classification reserve')
  const {
    taxonomy_review_operations: operations,
    taxonomy_review_operations_total: total,
    taxonomy_review_operations_offset: offset,
  } = value
  if ((operations !== undefined || total !== undefined || offset !== undefined)
    && (!Array.isArray(operations) || !operations.every(isReviewOperationSummary)
      || !isNonnegativeInteger(total) || !isNonnegativeInteger(offset))) {
    throw new Error('Invalid taxonomy review operations')
  }
  return value as unknown as ClassificationOverview
}
function decodePreparation(value: unknown): ClassificationPreparation {
  if (!isRecord(value) || typeof value.input_fingerprint !== 'string' || !/^[0-9a-f]{64}$/.test(value.input_fingerprint)
    || !Array.isArray(value.question_ids) || !Array.isArray(value.item_keys) || value.planned_requests !== 1) throw new Error('Invalid classification preparation')
  return value as unknown as ClassificationPreparation
}
export const classificationApi = {
  overview(signal?: AbortSignal, reviewOperationsOffset = 0): Promise<ClassificationOverview> {
    const query = reviewOperationsOffset ? `?review_operations_offset=${reviewOperationsOffset}` : ''
    return apiClient.request(`/api/question-bank/classification-reserve${query}`, { signal, decode: decodeOverview })
  },
  prepare(field: ClassificationField, itemKeys: string[]): Promise<ClassificationPreparation> {
    return apiClient.request('/api/question-bank/classification-reserve/prepare', { method: 'POST', readOnly: true, decode: decodePreparation,
      body: { field, item_keys: itemKeys } })
  },
  organize(prepared: ClassificationPreparation, token: string): Promise<JobResponse> {
    return apiClient.request('/api/question-bank/classification-jobs', { method: 'POST', decode: decodeJobResponse,
      body: { field: prepared.field, item_keys: prepared.item_keys, input_fingerprint: prepared.input_fingerprint, client_request_token: token } })
  },
  savedReturnAvailable(jobId: number, signal: AbortSignal): Promise<boolean> {
    return apiClient.request(`/api/question-bank/classification-jobs/${jobId}/saved-return`, {
      signal, decode(value) {
        if (!isRecord(value) || typeof value.available !== 'boolean') throw new Error('Invalid saved return status')
        return value.available
      },
    })
  },
  recover(request: ClassificationRequest): Promise<JobResponse> {
    return apiClient.request('/api/question-bank/classification-jobs', {
      method: 'POST', decode: decodeJobResponse, body: { ...request, recover_only: true },
    })
  },
  dismiss(jobId: number): Promise<JobResponse> {
    return apiClient.request('/api/question-bank/classification-jobs/'+jobId+'/dismiss', { method: 'POST', decode: decodeJobResponse })
  },
  publish(jobId: number, groupIds: string[]): Promise<JobResponse> {
    return apiClient.request('/api/question-bank/classification-jobs/'+jobId+'/publish', { method: 'POST', decode: decodeJobResponse,
      body: { group_ids: groupIds } })
  },
}
