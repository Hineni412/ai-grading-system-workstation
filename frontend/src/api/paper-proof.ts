import { apiClient } from './client'
import { isRecord } from './validation'

export interface ProofQuestion {
  id: number
  number: string
  type: string
  stem: string
  answer: string
  images: number
  page: number
}

export interface Proof {
  info?: string
  id: number
  title: string | null
  revision: string
  source: boolean
  issues: { number: string; message: string; page: number }[]
  questions: ProofQuestion[]
}

export type Original = { kind: 'pdf'; pages: number } |
  { kind: 'docx'; lines: { text: string; images: string[] }[] }

export interface StemPreview {
  text: string
  blocks: { text: string; html: string }[]
  pictures: string[]
  formulas: number
}
export interface ExtractionPlan {
  title: string
  revision: string
  extra: string[]
  items: {
    id: number
    number: string
    state: 'match' | 'review' | 'same' | 'skip'
    reason: string
    layout_only: boolean
    before: StemPreview
    after: StemPreview | null
  }[]
}

export function previewExtraction(id: number) {
  return apiClient.request(`/api/question-bank/papers/${id}/reextract`, {
    method: 'POST', timeoutMs: 300_000, cache: 'no-store',
    decode: raw => {
      if (!isRecord(raw) || typeof raw.revision !== 'string' || !Array.isArray(raw.extra)
          || !Array.isArray(raw.items) || raw.items.some(item => !isRecord(item)
            || !Number.isSafeInteger(item.id) || typeof item.layout_only !== 'boolean'
            || !isRecord(item.before) || (item.after !== null && !isRecord(item.after)))) {
        throw new Error('Invalid extraction preview')
      }
      return raw as unknown as ExtractionPlan
    },
  })
}

export function applyExtraction(id: number, revision: string, questionIds: number[]) {
  return apiClient.request(`/api/question-bank/papers/${id}/reextract`, {
    method: 'PUT', body: { revision, question_ids: questionIds }, timeoutMs: 300_000,
    decode: raw => {
      if (!isRecord(raw) || raw.updated !== questionIds.length) throw new Error('Invalid update count')
      return questionIds.length
    },
  })
}

function decode(raw: unknown): Proof {
  if (!isRecord(raw) || !Number.isSafeInteger(raw.id) || typeof raw.revision !== 'string'
    || !Array.isArray(raw.issues) || !Array.isArray(raw.questions)
    || raw.questions.some(q => !isRecord(q) || typeof q.stem !== 'string' || typeof q.answer !== 'string'
      || typeof q.number !== 'string' || !Number.isSafeInteger(q.id))) throw new Error('Invalid proof')
  return raw as unknown as Proof
}

export function getProof(id: number) {
  return apiClient.request(`/api/question-bank/papers/${id}/proof`, { decode, cache: 'no-store' })
}
export function reread(id: number, query: string) {
  return apiClient.request('/api/question-bank/papers/' + id + '/reread?' + query, {
    method: 'POST', timeoutMs: 180_000, decode: raw => {
      if (!isRecord(raw) || typeof raw.text !== 'string') throw new Error('Invalid suggestion')
      return raw.text
    },
  })
}
export function saveProof(paper: Proof, patch: Record<string, unknown>) {
  return apiClient.request(`/api/question-bank/papers/${paper.id}/proof`, {
    method: 'PUT', body: { ...patch, revision: paper.revision }, decode, timeoutMs: 60_000,
  })
}
export function getOriginal(id: number): Promise<Original> {
  return apiClient.request(`/api/question-bank/papers/${id}/original`, {
    timeoutMs: 60_000, cache: 'no-store',
    decode: raw => {
      if (!isRecord(raw) || !(raw.kind === 'pdf' && Number.isSafeInteger(raw.pages)
        || raw.kind === 'docx' && Array.isArray(raw.lines))) throw new Error('Invalid source')
      return raw as unknown as Original
    },
  })
}
