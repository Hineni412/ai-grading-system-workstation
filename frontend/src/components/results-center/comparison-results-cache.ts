import { reactive } from 'vue'
import { fetchResultsCenter, type ResultsCenterResponse } from '../../api/results-center'

/**
 * 上一场对比只需学生和考试汇总，同场请求可复用，
 * 供成绩总览面板的 previousResults 与学生抽屉的对比行共用。
 */
const cache = new Map<number, Promise<ResultsCenterResponse>>()
const revisions = reactive(new Map<number, number>())

export function comparisonResultsRevision(sessionId: number): number {
  return revisions.get(sessionId) ?? 0
}

export function loadComparisonResults(sessionId: number): Promise<ResultsCenterResponse> {
  const cached = cache.get(sessionId)
  if (cached) return cached
  const promise = fetchResultsCenter(sessionId, undefined, false)
  promise.catch(() => {
    if (cache.get(sessionId) === promise) cache.delete(sessionId)
  })
  cache.set(sessionId, promise)
  return promise
}

export function invalidateComparisonResults(sessionId?: number): void {
  for (const id of sessionId === undefined ? [...cache.keys()] : [sessionId]) {
    if (cache.delete(id)) revisions.set(id, comparisonResultsRevision(id) + 1)
  }
}
