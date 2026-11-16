import type { JobResponse } from '../../api/jobs'
import type { ClassificationField, ClassificationPreparation } from '../../api/question-bank-classification'
import { isRecord } from '../../api/validation'
import { isQuestionIdList, matchesSubmittedQuestionIds } from './use-paid-question-bank-job'

const PENDING_PREFIX = 'qb-classification-pending:'
const REQUEST_TOKEN = /^[0-9a-f]{32}$/
const INPUT_FINGERPRINT = /^[0-9a-f]{64}$/
const FIELD_LABELS: Record<ClassificationField, string> = {
  types: '题型', knowledge: '知识点', skills: '关键步骤', ability: '能力',
  method: '解题方法', thought: '数学思想', model: '数学模型', special_type: '特殊考法',
}
const FIELDS = Object.keys(FIELD_LABELS) as ClassificationField[]

export function classificationPendingKey(field: ClassificationField): string {
  return PENDING_PREFIX + field
}

export function isClassificationPendingKey(key: string): boolean {
  return key.startsWith(PENDING_PREFIX)
    && FIELDS.includes(key.slice(PENDING_PREFIX.length) as ClassificationField)
}

function isItemKeyList(value: unknown): value is string[] {
  return Array.isArray(value) && value.length > 0
    && value.every(key => typeof key === 'string' && key.length > 0)
}

export function readClassificationPreparation(value: unknown, field: ClassificationField): ClassificationPreparation | null {
  if (!isRecord(value) || value.field !== field || typeof value.label !== 'string'
    || typeof value.input_fingerprint !== 'string' || !INPUT_FINGERPRINT.test(value.input_fingerprint)
    || !isItemKeyList(value.item_keys) || !isQuestionIdList(value.question_ids)
    || value.question_count !== new Set(value.question_ids).size
    || !Number.isSafeInteger(value.item_count) || value.planned_requests !== 1) return null
  return value as unknown as ClassificationPreparation
}

export function pendingClassificationFields(): Pick<ClassificationPreparation, 'field' | 'label' | 'question_count'>[] {
  const fields: Pick<ClassificationPreparation, 'field' | 'label' | 'question_count'>[] = []
  try {
    for (const field of FIELDS) {
      const key = classificationPendingKey(field)
      const raw = localStorage.getItem(key)
      if (!raw) continue
      try {
        const saved: unknown = JSON.parse(raw)
        if (!isRecord(saved) || typeof saved.token !== 'string' || !REQUEST_TOKEN.test(saved.token)) continue
        const preparation = readClassificationPreparation(saved.preparation, field)
        if (preparation) fields.push({ field, label: preparation.label, question_count: preparation.question_count })
      } catch {
        // A malformed old record does not hide valid pending confirmations.
      }
    }
  } catch {
    return fields
  }
  return fields
}

function matchesItemKeys(value: unknown, keys: string[]): boolean {
  if (!isItemKeyList(value)) return false
  const expected = new Set(keys)
  const actual = new Set(value)
  return actual.size === expected.size && [...actual].every(key => expected.has(key))
}

function requestReference(job: JobResponse, token: string): Record<string, unknown> | null {
  const refs = job.payload.classification_request_refs
  const ref = isRecord(refs) ? refs[token] : undefined
  return isRecord(ref) ? ref : null
}

export function matchesClassificationRequest(job: JobResponse, preparation: ClassificationPreparation, token: string): boolean {
  const payload = job.payload
  if (payload.field !== preparation.field
    || typeof payload.input_fingerprint !== 'string' || !INPUT_FINGERPRINT.test(payload.input_fingerprint)
    || !isItemKeyList(payload.item_keys) || !isQuestionIdList(payload.question_ids)) return false
  if (payload.client_request_token !== token) {
    const ref = requestReference(job, token)
    if (!ref || ref.input_fingerprint !== preparation.input_fingerprint
      || !matchesItemKeys(ref.item_keys, preparation.item_keys)) return false
    if (ref.disposition === 'existing_field') return true
    if (ref.disposition !== 'same_input') return false
  }
  return payload.input_fingerprint === preparation.input_fingerprint
    && matchesItemKeys(payload.item_keys, preparation.item_keys)
    && matchesSubmittedQuestionIds(job, preparation.question_ids)
}

export function classificationRecoveryRequest(job: JobResponse | null | undefined, field: ClassificationField) {
  if (!job || job.job_type !== 'classification_organize'
    || (job.status !== 'failed' && job.status !== 'cancelled')) return null
  const { field: actualField, item_keys, input_fingerprint, client_request_token } = job.payload
  if (actualField !== field || !isItemKeyList(item_keys)
    || typeof input_fingerprint !== 'string' || !INPUT_FINGERPRINT.test(input_fingerprint)
    || typeof client_request_token !== 'string' || !REQUEST_TOKEN.test(client_request_token)) return null
  return { field, item_keys, input_fingerprint, client_request_token }
}

export function trackedClassificationRecovery(job: JobResponse) {
  const field = job.payload.field as ClassificationField
  if (!FIELDS.includes(field) || !classificationRecoveryRequest(job, field)
    || !isQuestionIdList(job.payload.question_ids)) return null
  return { id: job.id, field, label: FIELD_LABELS[field],
    questionCount: new Set(job.payload.question_ids).size }
}
