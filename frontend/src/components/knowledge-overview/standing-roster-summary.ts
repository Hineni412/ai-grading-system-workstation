import type { TrainingOverviewStanding } from '../../api/training'
import type { StandingTarget, StudentStandingTargets } from './model'

type RosterStudent = {
  targets: StudentStandingTargets
  standing: TrainingOverviewStanding | null
}

type CommonTarget = Pick<StandingTarget, 'node' | 'chapter'> & {
  weak: number
  concern: number
  observed: number
}

export function summarizeStandingRoster(students: RosterStudent[], trendStep: number) {
  const coverage = { weak: 0, unsteady: 0, stable: 0, insufficient: 0, unobserved: 0 }
  const movement = { up: 0, flat: 0, down: 0, insufficient: 0 }
  const byTarget = new Map<string, CommonTarget>()

  for (const { targets, standing } of students) {
    const { weak, unsteady, stable } = targets.distribution
    if (weak) coverage.weak += 1
    else if (unsteady) coverage.unsteady += 1
    else if (stable) coverage.stable += 1
    else if (targets.items.length) coverage.insufficient += 1
    else coverage.unobserved += 1

    const trend = standing?.trend
    if (trend == null) movement.insufficient += 1
    else if (trend >= trendStep) movement.up += 1
    else if (trend <= -trendStep) movement.down += 1
    else movement.flat += 1

    for (const { node, chapter, tier } of targets.items) {
      let entry = byTarget.get(node.knowledge_key)
      if (!entry) {
        entry = { node, chapter, weak: 0, concern: 0, observed: 0 }
        byTarget.set(node.knowledge_key, entry)
      }
      entry.observed += 1
      if (tier === 'weak') entry.weak += 1
      if (tier === 'weak' || tier === 'unsteady') entry.concern += 1
    }
  }

  const allCommon = [...byTarget.values()]
    .filter(target => target.concern >= 2)
    .sort((a, b) => b.concern - a.concern || b.weak - a.weak || b.observed - a.observed || a.node.knowledge_key.localeCompare(b.node.knowledge_key))

  return { total: students.length, coverage, movement, common: allCommon.slice(0, 7), allCommon }
}

export type StandingRosterSummary = ReturnType<typeof summarizeStandingRoster>
