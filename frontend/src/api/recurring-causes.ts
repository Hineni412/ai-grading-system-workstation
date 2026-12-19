import { apiClient } from './client'
import { isInteger, isNonnegativeInteger, isRecord, isRevision } from './validation'

interface Observation {
  action: string
  pattern: string
  writing: boolean
  refs: Array<{ exam: string; q: string; step: string; quote: string }>
}

interface StandardAction {
  name: string
  volume: number
  chapter: string
  exams: number
  errors: number
  observed: number
  mechanisms: Record<string, number>
  patterns: Observation[]
  sources: Array<{ exam: string; q: string }>
}

export interface RecurringCauses {
  revision: string
  cached: boolean
  exams: number
  skipped: number
  inputs: number
  omitted: number
  eligible_exams: number
  cards: StandardAction[]
  extra: Observation[]
}

function source(v: unknown) {
  return isRecord(v) && typeof v.exam === 'string' && typeof v.q === 'string'
}

function observation(v: unknown) {
  return isRecord(v) && typeof v.action === 'string' && typeof v.pattern === 'string'
    && typeof v.writing === 'boolean' && Array.isArray(v.refs) && v.refs.length >= 2
    && v.refs.every(r => source(r) && typeof r.step === 'string' && typeof r.quote === 'string')
}

function decode(v: unknown): RecurringCauses {
  if (!isRecord(v) || !isRevision(v.revision) || typeof v.cached !== 'boolean'
    || ![v.exams, v.skipped, v.inputs, v.omitted, v.eligible_exams].every(isNonnegativeInteger)
    || !Array.isArray(v.extra) || !v.extra.every(observation)
    || !Array.isArray(v.cards) || !v.cards.every(c => isRecord(c)
      && typeof c.name === 'string' && isNonnegativeInteger(c.volume) && typeof c.chapter === 'string'
      && isInteger(c.exams, 2) && isInteger(c.errors, 2) && isInteger(c.observed, 2)
      && isRecord(c.mechanisms) && Object.values(c.mechanisms).every(isNonnegativeInteger)
      && Array.isArray(c.sources) && c.sources.every(source)
      && Array.isArray(c.patterns) && c.patterns.every(observation))) {
    throw new Error('Invalid recurring causes')
  }
  return v as unknown as RecurringCauses
}

export function recurringCauses(studentId: string, volume: string, signal: AbortSignal) {
  const query = new URLSearchParams({ curriculum_volume_id: volume })
  return apiClient.request('/api/students/' + encodeURIComponent(studentId) + '/recurring-causes?' + query, {
    signal, decode, cache: 'no-store', timeoutMs: 60_000,
  })
}
