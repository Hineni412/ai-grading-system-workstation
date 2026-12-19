import type { InjectionKey } from 'vue'
import { apiClient } from '../../api/client'
import { decodeWorkbenchOverview } from '../../api/workbench'
import { decodeResultsCenterResponse, rememberResultsTag } from '../../api/results-center'
import { decodeOverviewFindings } from '../../api/overview-findings'
import { decodeRegionReadiness } from '../../api/template-regions'
import { isStatus as isAnalysisStatus } from '../../api/session-question-bank-sync'
import { decodeTrainingPaperList } from '../../api/training-paper-list'
import { isSessionListResponse, type SessionSummary } from '../../api/sessions'
import { isRecord } from '../../api/validation'

export function canReadScores(exam: SessionSummary) {
  return exam.has_results !== false && (exam.kind === 'zhixue_import'
    || ['completed', 'finished'].includes(exam.grading_state ?? ''))
}

export async function fetchInitialWorkbench(path: string, signal?: AbortSignal) {
  const params = new URLSearchParams(path.split('?')[1])
  const id = Number(params.get('session_id'))
  const volume = params.get('curriculum_volume_id')
  let tag: string | null = null
  const home = apiClient.request(path, {
    signal,
    cache: 'no-store',
    priority: 'high',
    onResponseHeaders: headers => { tag = headers.get('x-results-etag') },
    timeoutMs: 4000,
    decode(payload) {
      if (!isRecord(payload)) throw new Error('工作台响应不完整')
      const value = payload.home
      if (!isRecord(value) || !isSessionListResponse(value.sessions) || !isAnalysisStatus(value.analysis)) {
        throw new Error('工作台数据不完整')
      }
      const sessions = value.sessions.items.filter(session => !session.is_deleted)
      const exam = sessions.find(s => s.id === id)
      const overview = decodeWorkbenchOverview(value.overview)
      const readiness = decodeRegionReadiness(value.readiness)
      const results = payload.results ? rememberResultsTag(decodeResultsCenterResponse(payload.results), tag) : undefined
      const current = overview.current_session
      if (!exam || !current || current.is_deleted || exam.kind !== current.kind || current.id !== id
        || current.name !== exam.name || (volume && current.curriculum_volume_id !== volume)
        || readiness.session_id !== id || (results && results.session_id !== id)
        || (volume && volume !== exam.curriculum_volume_id)
        || overview.recent_sessions.some(({ session }) => session.is_deleted
          || (volume && session.curriculum_volume_id !== volume)
          || !sessions.some(s => s.id === session.id && s.name === session.name && s.kind === session.kind))) {
        throw new Error('工作台考试已变化')
      }
      return { sessions, id, volume, reads: {
        overview, readiness, analysis: value.analysis, results,
        training: value.training === undefined ? null : decodeTrainingPaperList(value.training),
        findings: value.findings ? { ...decodeOverviewFindings(value.findings), follow: [] } : undefined,
      } }
    },
  })
  return home
}

export type InitialWorkbench = Awaited<ReturnType<typeof fetchInitialWorkbench>>
export const initialWorkbenchKey: InjectionKey<() => InitialWorkbench | undefined> = Symbol('initialWorkbench')
