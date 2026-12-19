import type { LocationQuery } from 'vue-router'

export type CauseView = 'mechanisms' | 'steps' | 'cross'
export type CauseLink = { causeView: 'mechanisms'; mechanism: string } | { causeView: 'steps'; step: string } | { causeView: 'cross' }

function single(value: LocationQuery[string] | undefined) {
  return typeof value === 'string' && value ? value : undefined
}

export function causeLocation(query: LocationQuery): CauseLink {
  const focus = single(query.focus)
  const step = single(query.step) ?? single(query.steps)
  const mechanism = (single(query.mechanism) ?? single(query.mechanisms) ?? single(query.theme)
    ?? (query.causeView === 'mechanisms' ? focus : '') ?? '').split('|').pop() ?? ''
  if (query.causeView === 'cross') {
    return step ? { causeView: 'steps', step } : mechanism ? { causeView: 'mechanisms', mechanism } : { causeView: 'cross' }
  }
  if (query.causeView === 'steps' || (query.causeView !== 'mechanisms' && !mechanism)) {
    return { causeView: 'steps', step: step ?? focus ?? '' }
  }
  return { causeView: 'mechanisms', mechanism }
}

export function sharesClass(tab: string) {
  return ['overview', 'analysis', 'causes', 'lesson'].includes(tab)
}
