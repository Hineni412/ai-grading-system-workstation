import { apiClient } from './client'
import { isRecord } from './validation'
import type { TrainingPaperListResponse, TrainingPaperSummary } from './training'

const PAPER_STAGES = new Set(['draft', 'to_print', 'print_failed', 'scan_issue', 'waiting',
  'to_judge', 'to_review', 'to_publish', 'done', 'to_export', 'exported'])
const PAPER_GROUPS = new Set(['needs_you', 'waiting', 'done', 'older'])

export function isPaperSummary(value: unknown): value is TrainingPaperSummary {
  if (!isRecord(value) || typeof value.draft_id !== 'string' || !value.draft_id
    || (value.kind !== 'training' && value.kind !== 'handout')
    || typeof value.title !== 'string' || !PAPER_STAGES.has(String(value.stage))
    || !PAPER_GROUPS.has(String(value.group)) || !isRecord(value.counts)) return false
  return Object.values(value.counts)
    .every(count => Number.isSafeInteger(count) && Number(count) >= 0)
    && Array.isArray(value.missing_student_names)
    && value.missing_student_names.every(name => typeof name === 'string')
}

export function decodeTrainingPaperList(value: unknown): TrainingPaperListResponse {
  if (!isRecord(value) || !Array.isArray(value.items) || !value.items.every(isPaperSummary)
    || !Number.isSafeInteger(value.older_total) || !Number.isSafeInteger(value.older_offset)) {
    throw new Error('Invalid training paper list')
  }
  return value as unknown as TrainingPaperListResponse
}

export async function listTrainingPapers(olderOffset = 0, signal?: AbortSignal): Promise<TrainingPaperListResponse> {
  return apiClient.request(`/api/training/papers?older_offset=${olderOffset}`, {
    signal, decode: decodeTrainingPaperList,
  })
}
