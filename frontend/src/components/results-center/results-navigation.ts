import type { LocationQuery } from 'vue-router'

export type CauseView = 'mechanisms' | 'steps' | 'cross'
export type CauseLink = { causeView: 'mechanisms'; mechanism: string } | { causeView: 'steps'; step: string } | { causeView: 'cross' }

function single(value: LocationQuery[string] | undefined) {
  return typeof value === 'string' && value ? value : undefined
}

export function causeLocation(query: LocationQuery): CauseLink {
  const mechanism = (single(query.mechanism) ?? single(query.theme) ?? '').split('|').pop() ?? ''
  if (query.causeView === 'cross') {
    const step = single(query.step)
    return step ? { causeView: 'steps', step } : mechanism ? { causeView: 'mechanisms', mechanism } : { causeView: 'cross' }
  }
  if (query.causeView === 'steps' || (!query.causeView && !query.theme && !query.mechanism)) {
    return { causeView: 'steps', step: single(query.step) ?? '' }
  }
  return { causeView: 'mechanisms', mechanism }
}

export function sharesClass(tab: string) {
  return ['overview', 'analysis', 'causes', 'lesson'].includes(tab)
}
