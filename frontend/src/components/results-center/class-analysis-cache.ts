import type { ClassAnalysisResponse } from '../../api/class-analysis'
import { getOverviewFindings, type OverviewFindingsData } from '../../api/overview-findings'

// 总览与试题诊断按读取范围保存，避免总览的精简数据覆盖完整诊断；
// 成绩刷新、错因整理完成或错因修改后按考试失效。
const cache = new Map<string, ClassAnalysisResponse>()
const MAX_ENTRIES = 12
const findings = new Map<string, { request: Promise<OverviewFindingsData>; controller: AbortController }>()

export function readFindings(sessionId: number, scope: string | null, revision: number) {
  const key = sessionId + '::' + JSON.stringify([scope, revision])
  const cached = findings.get(key)
  if (cached) return cached.request
  const controller = new AbortController()
  const request = getOverviewFindings(sessionId, scope, controller.signal).catch(error => {
    if (findings.get(key)?.controller === controller) findings.delete(key)
    throw error
  })
  if (findings.size >= MAX_ENTRIES) findings.delete(findings.keys().next().value!)
  findings.set(key, { request, controller })
  return request
}

export function cachedClassAnalysis(
  sessionId: number,
  className: string,
  view: 'overview' | 'results_overview' = 'overview',
): ClassAnalysisResponse | null {
  return cache.get(`${sessionId}::${view}::${className}`) ?? null
}

export function rememberClassAnalysis(
  sessionId: number,
  className: string,
  value: ClassAnalysisResponse,
  view: 'overview' | 'results_overview' = 'overview',
): void {
  if (cache.size >= MAX_ENTRIES) {
    cache.delete(cache.keys().next().value!)
  }
  cache.set(`${sessionId}::${view}::${className}`, value)
}

export function invalidateClassAnalysis(sessionId?: number): void {
  for (const [key, entry] of findings) {
    if (sessionId === undefined || key.startsWith(`${sessionId}::`)) {
      entry.controller.abort()
      findings.delete(key)
    }
  }
  for (const key of [...cache.keys()]) {
    if (sessionId === undefined || key.startsWith(`${sessionId}::`)) cache.delete(key)
  }
}
