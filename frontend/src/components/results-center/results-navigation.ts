import type { LocationQuery } from 'vue-router'

export type CauseView = 'mechanisms' | 'steps' | 'cross'
export type CauseLink = { causeView: 'mechanisms'; mechanism: string } | { causeView: 'steps'; step: string } | { causeView: 'cross' }

function single(value: LocationQuery[string] | undefined) {
  return typeof value === 'string' && value ? value : undefined
}

export function causeLocation(query: LocationQuery): CauseLink {
  if (query.causeView === 'cross') return { causeView: 'cross' }
  if (query.causeView === 'steps') return { causeView: 'steps', step: single(query.step) ?? '' }
  return { causeView: 'mechanisms', mechanism: single(query.mechanism) ?? single(query.theme) ?? '' }
}

export function sharesClass(tab: string) {
  return ['overview', 'analysis', 'causes', 'lesson'].includes(tab)
}
