import { apiClient } from './client'
import { isRecord, isStringArray, isFiniteNumber, requireSessionId } from './validation'

export type ScoreNote = { row_ids: string[]; text: string; anchor: string | null }
export interface SuggestionPatch {
  score?: number
  core_goal?: string
  required_elements?: string[]
  deduction_rules?: string[]
  equivalent_rules?: string[]
  standard_answer?: string
  accepted_answers?: string[]
  part_deduction_rules?: string[]
  step_id?: string
  row_id?: string
  justification?: string
  answer_anchor?: string
}
export type ScoreSuggestion = { message: string } | {
  operation: 'edit' | 'split' | 'merge'; patches: SuggestionPatch[]
}

function isPatch(raw: unknown): raw is SuggestionPatch {
  return isRecord(raw) && Object.entries(raw).every(([field, value]) => {
    if (field === 'score') return isFiniteNumber(value) && value >= 0
    if (['core_goal', 'standard_answer', 'step_id', 'row_id', 'justification', 'answer_anchor'].includes(field)) {
      return typeof value === 'string' && Boolean(value.trim())
    }
    return ['required_elements', 'equivalent_rules', 'deduction_rules', 'accepted_answers',
      'part_deduction_rules'].includes(field) && isStringArray(value)
  })
}

export function requestScoreSuggestions(id: number, revision: string, notes: ScoreNote[]) {
  return apiClient.request<ScoreSuggestion[]>(`/api/sessions/${requireSessionId(id)}/config/editor/suggestions`, {
    method: 'POST', readOnly: true, timeoutMs: 240000,
    body: { revision, notes, confirmed: true, request_limit: 1 },
    decode(value) {
      if (!isRecord(value) || value.revision !== revision || !Array.isArray(value.items)
        || value.items.length !== notes.length) throw new Error('Invalid score suggestions')
      return value.items.map((item, i) => {
        if (!isRecord(item)) throw new Error('Invalid suggestion')
        if (typeof item.message === 'string' && item.message) return { message: item.message }
        const { operation, patches } = item
        const sources = notes[i]!.row_ids
        if (!Array.isArray(patches) || !patches.every(isPatch)
          || (operation !== 'edit' && operation !== 'split' && operation !== 'merge')
          || (operation === 'edit' && (patches.length !== sources.length || patches.some(p => p.step_id || p.row_id)))
          || (operation === 'merge' && (patches.length !== 1 || sources.length < 2))
          || (operation === 'split' && (patches.length < 2 || sources.length !== 1))
          || (operation !== 'edit' && (patches[0]?.row_id !== sources[0] ||
            patches.some(p => !p.row_id || !p.step_id || !p.core_goal || !p.required_elements?.length || p.score === undefined)))) {
          throw new Error('Invalid score patches')
        }
        return { operation, patches }
      })
    },
  })
}
