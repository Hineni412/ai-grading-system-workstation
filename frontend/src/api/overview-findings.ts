import { apiClient } from './client'
import { isFiniteNumber, isNonnegativeInteger, isPositiveInteger, isRecord, isStringArray, requireSessionId } from './validation'

interface ScoredLoss {
  student_id: number
  question_id: string
  score: number
  max_score: number
}

export interface Finding extends ScoredLoss {
  kind: string
  step: number | null
  goal: string
  skill: { key: string; label: string } | null
  group: number | null
  title: string
  ink: string
  refs: string[]
  note: string
}

export interface PriorFinding {
  student_id: number
  kind: string
  session_id: number
  session_name: string
  question_ids: string[]
}

export interface OverviewFindingsData {
  facts: Finding[]
  statuses: (ScoredLoss & { state: 'blank' | 'unfinished' | 'unknown' })[]
  history: PriorFinding[]
}

function scored(v: Record<string, unknown>) {
  return isPositiveInteger(v.student_id) && typeof v.question_id === 'string'
    && isFiniteNumber(v.score) && isFiniteNumber(v.max_score) && v.score < v.max_score
}
function nullableIndex(v: unknown) {
  return v === null || isNonnegativeInteger(v)
}

export function decodeOverviewFindings(v: unknown): OverviewFindingsData {
  if (!isRecord(v) || !Array.isArray(v.facts) || !Array.isArray(v.statuses) || !Array.isArray(v.history)
    || !v.facts.every(f => isRecord(f) && scored(f) && typeof f.kind === 'string' && f.kind
      && nullableIndex(f.step) && nullableIndex(f.group) && typeof f.title === 'string'
      && typeof f.goal === 'string' && typeof f.note === 'string' && typeof f.ink === 'string'
      && isStringArray(f.refs) && (f.skill === null || (isRecord(f.skill)
        && typeof f.skill.key === 'string' && typeof f.skill.label === 'string')))
    || !v.statuses.every(s => isRecord(s) && scored(s)
      && (s.state === 'blank' || s.state === 'unfinished' || s.state === 'unknown'))
    || !v.history.every(h => isRecord(h) && isPositiveInteger(h.student_id) && isPositiveInteger(h.session_id)
      && typeof h.kind === 'string' && typeof h.session_name === 'string' && isStringArray(h.question_ids))) {
    throw new Error('无法读取本场失分步骤')
  }
  return v as unknown as OverviewFindingsData
}

export function getOverviewFindings(session: number, scope: string | null, signal: AbortSignal) {
  const suffix = scope === null ? '' : '?' + new URLSearchParams({ class_name: scope })
  return apiClient.request('/api/sessions/' + requireSessionId(session) + '/class-analysis/overview-findings' + suffix,
    { signal, decode: decodeOverviewFindings })
}
