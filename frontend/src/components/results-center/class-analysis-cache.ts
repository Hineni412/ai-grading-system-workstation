import type { ClassAnalysisResponse } from '../../api/class-analysis'

// 总览与试题诊断按读取范围保存，避免总览的精简数据覆盖完整诊断；
// 成绩刷新、错因整理完成或错因修改后按考试失效。
const cache = new Map<string, ClassAnalysisResponse>()
const MAX_ENTRIES = 12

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
  for (const key of [...cache.keys()]) {
    if (sessionId === undefined || key.startsWith(`${sessionId}::`)) cache.delete(key)
  }
}
