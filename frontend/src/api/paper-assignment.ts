import { apiClient } from './client'
import { isRecord, isNonnegativeInteger, isPositiveInteger } from './validation'

export interface PaperAssignment {
  paper_id: number
  student_id: number | null
  student_name: string | null
  result_id: number | null
  discarded: boolean
}
export interface PaperAssignments { revision: number; papers: PaperAssignment[] }
export type PaperAssignmentChange =
  | { action: 'unlink' | 'claim'; studentId: number }
  | { action: 'discard' | 'restore' }

export interface UnclaimedPaper {
  paper_id: number
  revision: number
  discarded: boolean
  released_from: string
  released_at: string
  score: number
  max_score: number
  front_available: boolean
  back_available: boolean
  items: { question_id: string; score: number; reason: string | null; teacher_final: boolean }[]
}

function decodeAssignments(value: unknown): PaperAssignments {
  if (!isRecord(value) || !isNonnegativeInteger(value.revision) || !Array.isArray(value.papers)
    || !value.papers.every(row => isRecord(row) && isPositiveInteger(row.paper_id)
      && (row.student_id === null || isPositiveInteger(row.student_id))
      && (row.student_name === null || typeof row.student_name === 'string')
      && typeof row.discarded === 'boolean'
      && (row.result_id === null || isPositiveInteger(row.result_id)))) throw new Error('无法读取答卷对应，请重试。')
  return value as unknown as PaperAssignments
}
function decodePaper(value: unknown): UnclaimedPaper {
  if (!isRecord(value) || !isPositiveInteger(value.paper_id) || !isNonnegativeInteger(value.revision)
    || typeof value.discarded !== 'boolean'
    || typeof value.released_from !== 'string' || typeof value.released_at !== 'string'
    || typeof value.score !== 'number' || typeof value.max_score !== 'number'
    || typeof value.front_available !== 'boolean' || typeof value.back_available !== 'boolean'
    || !Array.isArray(value.items) || !value.items.every(row => isRecord(row)
      && typeof row.question_id === 'string' && typeof row.score === 'number'
      && (row.reason === null || typeof row.reason === 'string') && typeof row.teacher_final === 'boolean')) {
    throw new Error('无法读取保留的批改结果，请重试。')
  }
  return value as unknown as UnclaimedPaper
}

export const paperAssignmentsApi = {
  list(sessionId: number) {
    return apiClient.request(`/api/sessions/${sessionId}/paper-assignments`, { decode: decodeAssignments })
  },
  detail(sessionId: number, paperId: number) {
    return apiClient.request(`/api/sessions/${sessionId}/papers/${paperId}/unclaimed`, { decode: decodePaper })
  },
  change(sessionId: number, paperId: number, revision: number, change: PaperAssignmentChange) {
    return apiClient.request(`/api/sessions/${sessionId}/papers/${paperId}/assignment/${change.action}`, {
      method: 'POST',
      body: {
        expected_revision: revision,
        ...('studentId' in change ? { student_id: change.studentId } : {}),
      },
      decode(value) {
        if (!isRecord(value) || value.paper_id !== paperId
          || ('studentId' in change ? value.backup_created !== true : value.discarded !== (change.action === 'discard'))) {
          throw new Error('保存结果无法确认，请刷新核对。')
        }
        return value
      },
    })
  },
}
